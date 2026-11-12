"""Official-client account jobs use a live, bounded worker queue."""
import copy
import os
import tempfile
from pathlib import Path
from uuid import uuid4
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


class AccountDeduplicationTests(unittest.TestCase):
    def account(self, identifier, key):
        return {'id': identifier, 'provider': 'openai', 'access_type': 'subscription', 'enabled': True,
                'credential_file': '/private/'+identifier+'/credentials.json',
                'capabilities': {'credentialFingerprintSuffix': 'aabbccdd',
                    'accountIdentity': {'email': 'same@example.org', 'source': 'provider'},
                    'accountCredentialMetadata': {'credentialFingerprintSuffix': 'aabbccdd', 'providerAccountKey': key}}}

    def configuration(self, connections):
        return {'connections': connections, 'routing': {'preferredAccountId': connections[-1]['id'], 'tasks': {
            'topo_extraction': {'primary': {'model': 'gpt-6-luna', 'reasoningSettings': {'effort': 'medium'},
                'accountPreferences': [connections[-1]['id'], connections[0]['id']]}, 'fallbacks': []}}}}

    def database(self, configuration, *, paused=False, busy=False):
        db = Mock()
        row = {'revision': 1, 'paused': paused, 'configuration': configuration}
        db.execute.side_effect = lambda sql, *args: Mock(fetchone=Mock(return_value=(
            ({'active': True} if busy else None) if 'FROM agent_attempts' in sql else row)))
        return db

    def test_merge_preserves_canonical_id_and_models_rewrites_only_account_preferences(self):
        original, duplicate = self.account('original', 'same-account'), self.account('duplicate', 'same-account')
        original['capabilities']['verifiedConfigurations'] = [{'model': 'gpt-6.1-sol'}]
        configuration = self.configuration([original, duplicate]); db = self.database(configuration)
        with patch.object(accounts, 'ensure_credential_metadata', return_value=False), \
                patch.object(accounts, 'save') as save, patch.object(accounts, 'audit') as audit:
            self.assertEqual(accounts.reconcile_connections(db), ['duplicate'])
            self.assertEqual(configuration['connections'], [original])
            self.assertEqual(accounts.reconcile_connections(db), [])
        self.assertEqual(original['capabilities']['verifiedConfigurations'], [{'model': 'gpt-6.1-sol'}])
        self.assertEqual(configuration['routing']['preferredAccountId'], 'original')
        self.assertEqual(configuration['routing']['tasks']['topo_extraction']['primary'], {
            'model': 'gpt-6-luna', 'reasoningSettings': {'effort': 'medium'}, 'accountPreferences': ['original']})
        save.assert_called_once()
        self.assertEqual(audit.call_args.args[2], 'connection.duplicate_merged')
        self.assertTrue(audit.call_args.args[4]['historyPreserved'])

    def test_equal_display_emails_do_not_merge_different_provider_account_ids(self):
        configuration = self.configuration([self.account('one', 'provider-one'), self.account('two', 'provider-two')])
        with patch.object(accounts, 'ensure_credential_metadata', return_value=False), patch.object(accounts, 'save') as save:
            self.assertEqual(accounts.reconcile_connections(self.database(configuration)), [])
            self.assertEqual(len(configuration['connections']), 2)
            save.assert_not_called()

    def test_duplicate_removal_waits_for_active_account_work_and_respects_holds(self):
        configuration = self.configuration([self.account('one', 'same'), self.account('two', 'same')])
        with patch.object(accounts, 'ensure_credential_metadata', return_value=False), patch.object(accounts, 'save') as save:
            self.assertEqual(accounts.reconcile_connections(self.database(configuration, busy=True)), [])
            self.assertEqual(accounts.reconcile_connections(self.database(configuration, paused=True)), [])
            self.assertEqual(len(configuration['connections']), 2)
            save.assert_not_called()

    def test_repeated_sign_in_refreshes_the_established_connection_and_removes_placeholder(self):
        original, duplicate = self.account('original', 'same'), self.account('new', 'same')
        original['capabilities']['verifiedConfigurations'] = [{'model': 'gpt-6.1-sol'}]
        configuration = self.configuration([original, duplicate]); db = Mock()
        patch_value = {'credentialFingerprintSuffix': '11223344', 'accountIdentity': {'email': 'same@example.org', 'source': 'provider'}}
        with patch.object(accounts, 'credential_metadata', return_value={'credentialFingerprintSuffix': '11223344', 'providerAccountKey': 'same'}), \
                patch.object(accounts, 'load_credential', return_value={'fixture': 'private-session'}) as read, \
                patch.object(accounts, 'store_credentials', return_value=('/private/original/credentials.json', '11223344')) as write, \
                patch.object(accounts, 'audit'):
            result = accounts.finish_login(db, configuration, duplicate, ('/private/new/credentials.json', '11223344'), patch_value)
        self.assertIs(result, original)
        self.assertEqual(configuration['connections'], [original])
        self.assertEqual(original['capabilities']['verifiedConfigurations'], [{'model': 'gpt-6.1-sol'}])
        write.assert_called_once_with('original', {'fixture': 'private-session'})
        read.assert_called_once_with('/private/new/credentials.json')

    def test_credential_writer_sets_the_exact_group_required_by_the_client(self):
        with tempfile.TemporaryDirectory(prefix='rockingest-credential-fixture-') as root, patch.object(accounts, 'ROOT', Path(root)):
            path, _ = accounts.store_credentials(str(uuid4()), {'auth_mode': 'chatgpt', 'tokens': {'account_id': 'fixture'}})
            metadata = Path(path).stat()
            self.assertEqual((metadata.st_uid, metadata.st_gid, metadata.st_mode & 0o777), (0, 0, 0o400))

    def test_legacy_private_credential_owner_is_repaired_without_weakening_validation(self):
        with tempfile.TemporaryDirectory(prefix='rockingest-credential-fixture-') as root, patch.object(accounts, 'ROOT', Path(root)):
            identifier = str(uuid4())
            path, suffix = accounts.store_credentials(identifier, {'auth_mode': 'chatgpt', 'tokens': {'account_id': 'fixture'}})
            os.chown(path, 0, 62005)
            account = self.account(identifier, 'uncached'); account['credential_file'] = path
            account['capabilities']['credentialFingerprintSuffix'] = suffix
            metadata = accounts.credential_metadata(account)
            self.assertEqual(Path(path).stat().st_gid, 0)
            self.assertEqual(len(metadata['providerAccountKey']), 64)
            self.assertEqual(metadata, accounts.credential_metadata(account))

    def test_unsafe_credential_is_rejected_and_not_repaired(self):
        with tempfile.TemporaryDirectory(prefix='rockingest-credential-fixture-') as root, patch.object(accounts, 'ROOT', Path(root)):
            path = Path(root)/'unsafe'; path.write_text('{}'); path.chmod(0o644)
            account = self.account('unsafe', None); account['credential_file'] = str(path)
            with self.assertRaises(RuntimeError):
                accounts.credential_metadata(account)
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)


    def test_anthropic_identity_uses_the_recorded_account_uuid_not_rotating_tokens(self):
        account = self.account('claude', None); account['provider'] = 'anthropic'
        account['capabilities']['credentialFingerprintSuffix'] = 'aabbccdd'
        with patch.object(accounts, 'load_credential', return_value={'accountUuid': 'uuid-a', 'claudeAiOauth': {'refreshToken': 'one'}}):
            first = accounts.credential_metadata(account)
        with patch.object(accounts, 'load_credential', return_value={'accountUuid': 'uuid-a', 'claudeAiOauth': {'refreshToken': 'two'}}):
            self.assertEqual(accounts.credential_metadata(account), first)
        with patch.object(accounts, 'load_credential', return_value={'accountUuid': 'uuid-b', 'claudeAiOauth': {'refreshToken': 'one'}}):
            self.assertNotEqual(accounts.credential_metadata(account)['providerAccountKey'], first['providerAccountKey'])
        with patch.object(accounts, 'load_credential', return_value={'claudeAiOauth': {'refreshToken': 'one'}}):
            self.assertIsNone(accounts.credential_metadata(account))

    def test_anthropic_sign_in_reads_the_clients_recorded_account(self):
        with tempfile.TemporaryDirectory(prefix='rockingest-claude-home-') as home:
            (Path(home)/'.claude.json').write_text('{"oauthAccount":{"accountUuid":"uuid-a","emailAddress":"climber@example.org"}}')
            self.assertEqual(accounts.anthropic_account(Path(home), accounts.time.monotonic()+1)['emailAddress'], 'climber@example.org')
            (Path(home)/'.claude.json').write_text('{"hasCompletedOnboarding":true}')
            with self.assertRaises(accounts.AccountTaskError) as raised:
                accounts.anthropic_account(Path(home), accounts.time.monotonic()+0.6)
            self.assertEqual(raised.exception.error_code, 'provider_identity_unavailable')

    def test_a_hyperlinked_sign_in_url_is_read_as_one_clean_link(self):
        # Claude Code 2.1.286 prints its sign-in URL as an OSC 8 hyperlink; the BEL once joined two copies into one link.
        url = 'https://claude.com/cai/oauth/authorize?code=true&client_id=c&state=abc'
        output = accounts.ANSI.sub('', f'Opening browser to sign in\x1b[0m\nIf the browser didn\'t open, visit: \x1b]8;;{url}\x07{url}\x1b]8;;\x07\nPaste code here if prompted > ')
        self.assertEqual(accounts.LINK.findall(output), [url])
        self.assertNotIn('\x07', output)

    def test_current_anthropic_login_page_is_published(self):
        self.assertIn('claude.com', accounts.LOGIN_HOSTS['anthropic'])

    def test_signing_in_again_reconnects_a_disconnected_account(self):
        # Disconnect archives the account; a later sign-in must make it routable again (2026-11-12).
        account = self.account('disconnected', 'same')
        account.update(enabled=False, credential_file=None)
        account['capabilities']['archivedAt'] = '2026-11-12T19:50:00+00:00'
        configuration = self.configuration([account])
        with patch.object(accounts, 'ensure_credential_metadata'):
            result = accounts.finish_login(Mock(), configuration, account, ('/private/new/credentials.json', 'aabbccdd'), {})
        self.assertEqual((result['enabled'], result['credential_file']), (True, '/private/new/credentials.json'))
        self.assertNotIn('archivedAt', result['capabilities'])

    def test_invalid_existing_credential_does_not_reject_a_valid_new_login(self):
        original, new = self.account('invalid-existing', 'old'), self.account('new', 'new-account')
        configuration = self.configuration([original, new])
        def metadata(account):
            if account is original:
                raise RuntimeError('credential_invalid')
            account['capabilities']['accountCredentialMetadata'] = {'providerAccountKey': 'new-account'}
        with patch.object(accounts, 'ensure_credential_metadata', side_effect=metadata):
            self.assertIs(accounts.finish_login(Mock(), configuration, new, (new['credential_file'], 'aabbccdd'), {}), new)
        self.assertEqual(len(configuration['connections']), 2)
