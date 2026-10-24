"""Account controls remove live authority while draining durable private work."""
import asyncio
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from uuid import UUID

from fastapi import HTTPException
from psycopg.types.json import Jsonb

import test_engine as fixtures
from rockingest_engine import accounts, provider, connection_health
from rockingest_engine.db import connect, uid


class AccountRemovalTests(TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(); self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.patch = patch.object(accounts, 'ROOT', self.root); self.patch.start(); self.addCleanup(self.patch.stop)
        self.identifier, self.other = uid(), uid()
        self.directory = self.root / self.identifier; self.directory.mkdir(mode=0o700)
        self.credential = self.directory / 'credentials.json'; self.credential.write_text('private fixture'); self.credential.chmod(0o400)
        self.other_directory = self.root / self.other; self.other_directory.mkdir(); (self.other_directory / 'credentials.json').write_text('unrelated')
        account = {'id': self.identifier, 'provider': 'openai', 'access_type': 'subscription',
                   'enabled': True, 'credential_file': str(self.credential), 'capabilities': {}}
        self.config = {'connections': [account, {**account, 'id': self.other, 'credential_file': str(self.other_directory / 'credentials.json')}],
            'routing': {'preferredAccountId': self.identifier, 'tasks': {'topo_extraction': {
                'primary': {'provider': 'openai', 'accountPreferences': [self.identifier, self.other]},
                'fallbacks': [{'provider': 'anthropic', 'accountPreferences': [self.identifier]}]}}}}
        with connect() as db:
            self.before = db.execute('SELECT configuration,revision,paused FROM settings WHERE id=1').fetchone()
            db.execute("INSERT INTO settings(id,configuration,revision,paused) VALUES(1,%s,7,false) ON CONFLICT(id) DO UPDATE SET configuration=excluded.configuration,revision=7,paused=false", (Jsonb(self.config),))
        self.addCleanup(self.restore)

    def restore(self):
        with connect() as db:
            db.execute('DELETE FROM agent_attempts WHERE connection_id=%s', (self.identifier,))
            if self.before:
                db.execute('UPDATE settings SET configuration=%s,revision=%s,paused=%s WHERE id=1', (Jsonb(self.before['configuration']), self.before['revision'], self.before['paused']))

    def remove(self):
        with connect() as db:
            result = accounts.remove_connection(db, UUID(self.identifier), 7, fixtures.ACTOR)
            cleanup = db.execute("SELECT id FROM account_tasks WHERE connection_id=%s AND kind='credential_cleanup'", (self.identifier,)).fetchone()['id']
        return result, cleanup

    def test_removal_forgets_routing_and_credentials_but_keeps_other_accounts_and_history(self):
        with connect() as db:
            login = accounts.task(db, self.identifier, 'login', {})
            db.execute("UPDATE account_tasks SET login_code='private',public='{\"userCode\":\"private\"}' WHERE id=%s", (login,))
        result, cleanup = self.remove()
        self.assertEqual(result['state'], 'removed'); self.assertEqual(result['revision'], 8)
        with connect() as db:
            config = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration']
            self.assertEqual([a['id'] for a in config['connections']], [self.other])
            self.assertIsNone(config['routing']['preferredAccountId'])
            policy = config['routing']['tasks']['topo_extraction']
            self.assertEqual(policy['primary']['accountPreferences'], [self.other])
            self.assertEqual(policy['fallbacks'][0]['accountPreferences'], [])
            self.assertEqual(db.execute('SELECT state,public,login_code FROM account_tasks WHERE id=%s', (login,)).fetchone(),
                             {'state': 'cancelled', 'public': {}, 'login_code': None})
        accounts.cleanup_credentials(cleanup); accounts.cleanup_credentials(cleanup)
        self.assertFalse(self.directory.exists()); self.assertTrue((self.other_directory / 'credentials.json').exists())
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s', (cleanup,)).fetchone()['state'], 'succeeded')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action='connection.credentials_removed'", (self.identifier,)).fetchone()['n'], 1)

    def test_current_native_request_finishes_before_credential_deletion(self):
        with connect() as db:
            db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,0,'topo_extraction',%s,'openai','fixture',7,'{}',%s,'running')""", (uid(),uid(),self.identifier,'a'*64))
        _, cleanup = self.remove()
        self.assertEqual(accounts.cleanup_credentials(cleanup), 5); self.assertTrue(self.credential.exists())
        with connect() as db: db.execute("UPDATE agent_attempts SET state='succeeded' WHERE connection_id=%s", (self.identifier,))
        accounts.cleanup_credentials(cleanup); self.assertFalse(self.directory.exists())
        with connect() as db: self.assertIsNotNone(db.execute('SELECT id FROM agent_attempts WHERE connection_id=%s', (self.identifier,)).fetchone())

    def test_cancelled_login_must_leave_its_worker_before_cleanup(self):
        with connect() as db:
            login = accounts.task(db, self.identifier, 'login', {})
            db.execute("UPDATE account_tasks SET state='running' WHERE id=%s", (login,))
            db.execute("UPDATE dbos.workflow_status SET status='PENDING' WHERE workflow_uuid=%s", ('account:'+login,))
        _, cleanup = self.remove()
        self.assertEqual(accounts.cleanup_credentials(cleanup), 5); self.assertTrue(self.credential.exists())
        with connect() as db: db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s", ('account:'+login,))
        accounts.cleanup_credentials(cleanup); self.assertFalse(self.directory.exists())

    def test_cleanup_retries_storage_errors_without_restoring_account_authority(self):
        _, cleanup = self.remove()
        with patch.object(accounts.shutil, 'rmtree', side_effect=PermissionError):
            self.assertEqual(accounts.run_account(str(cleanup)), 30)
        self.assertTrue(self.credential.exists())
        self.assertIsNone(accounts.run_account(str(cleanup))); self.assertFalse(self.directory.exists())

    def test_revision_conflict_preserves_connection_and_credentials(self):
        with connect() as db, self.assertRaises(HTTPException) as error:
            accounts.remove_connection(db, UUID(self.identifier), 6, fixtures.ACTOR)
        self.assertEqual(error.exception.detail['error'], 'settings_revision_changed'); self.assertTrue(self.credential.exists())

    def test_shared_or_symlinked_credentials_cannot_be_removed(self):
        with connect() as db:
            config=copy.deepcopy(self.config);config['connections'][1]['credential_file']=str(self.credential)
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(config),))
        with self.assertRaises(HTTPException) as error: self.remove()
        self.assertEqual(error.exception.detail['error'], 'connection_credential_shared')
        with connect() as db: db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.config),))
        self.credential.unlink();self.directory.rmdir();self.directory.symlink_to(self.other_directory)
        with self.assertRaises(HTTPException) as error: self.remove()
        self.assertEqual(error.exception.detail['error'], 'connection_credential_directory_invalid')
        self.assertTrue((self.other_directory/'credentials.json').exists())

    def test_enable_disable_preserves_authentication_and_routing(self):
        choice={'provider':'openai','accessType':'subscription'}
        for enabled,revision in [(False,7),(True,8)]:
            request=SimpleNamespace(json=AsyncMock(return_value={'enabled':enabled,'expectedRevision':revision}),headers={'x-engine-actor':fixtures.ACTOR})
            asyncio.run(accounts.update(UUID(self.identifier),request))
            with connect() as db: config=db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration']
            self.assertEqual(config['routing'],self.config['routing']);self.assertTrue(self.credential.exists())
            self.assertEqual(self.identifier in [a['id'] for a in provider.configured_accounts(config,choice)],enabled)
            with connect() as db:self.assertEqual(connection_health.admits(db,self.config['connections'][0]),enabled)

    def test_removal_fences_a_previously_selected_healthy_account(self):
        account=self.config['connections'][0]
        with connect() as db:self.assertTrue(connection_health.admits(db,account))
        self.remove()
        with connect() as db:self.assertFalse(connection_health.admits(db,account))

    def test_cancelled_dispatch_cannot_revive_a_removed_or_disabled_account_task(self):
        with connect() as db: job=accounts.task(db,self.identifier,'catalog',{})
        original=accounts.lookup
        def cancel(config,identifier):
            with connect() as db:db.execute("UPDATE account_tasks SET state='cancelled' WHERE id=%s",(job,))
            return original(config,identifier)
        with patch.object(accounts,'lookup',side_effect=cancel),patch.object(accounts,'catalog',side_effect=AssertionError('cancelled task contacted provider')):
            accounts.run_account(job)
        with connect() as db:self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s',(job,)).fetchone()['state'],'cancelled')

    def test_removal_requires_the_exact_confirmation(self):
        request=SimpleNamespace(json=AsyncMock(return_value={'expectedRevision':7,'confirmConnectionId':self.other}))
        with patch.object(accounts,'connect') as connection,self.assertRaises(HTTPException) as error:
            asyncio.run(accounts.remove(UUID(self.identifier),request))
        self.assertEqual(error.exception.status_code,400);connection.assert_not_called()
