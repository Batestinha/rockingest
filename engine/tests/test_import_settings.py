import copy
import json
import unittest

from rockingest_engine.import_settings import change_backups, choice_key, provider_settings


class ImportSettingsTests(unittest.TestCase):
    def setUp(self):
        self.first = {'model': 'climb-a', 'provider': 'compatible', 'accessType': 'api', 'endpoint': 'https://example.org/models',
                      'reasoningSettings': {'effort': 'high'}, 'accountPreferences': ['one']}
        second = {**self.first, 'model': 'climb-b'}
        backup = {**self.first, 'model': 'climb-c'}
        self.policy = {'primary': self.first, 'fallbacks': [second, backup], 'primaryCount': 2, 'adaptive': {'enabled': True}}
        self.config = {'routing': {'version': 3, 'preferredAccountId': 'one', 'tasks': {'topo_extraction': self.policy,
            'topo_verification': {'primary': second, 'fallbacks': []}}}, 'connections': [
            {'id': 'one', 'provider': 'openai', 'access_type': 'subscription', 'enabled': True, 'name': 'Field',
             'credential_file': '/fake/credential', 'capabilities': {'credentialFingerprintSuffix': 'private-suffix',
             'verifiedConfigurations': [{'model': 'checked-d', 'reasoningSettings': {}, 'vision': True, 'nativeContract': 'v1'},
                                        {'model': 'never-tested-for-vision', 'vision': False, 'nativeContract': 'v1'}]}},
            {'id': 'old', 'name': 'Archived', 'enabled': False, 'capabilities': {'archivedAt': '2026-01-01'}}]}
        self.view = provider_settings(self.config, {'one': 'reauth_required'}, 7)

    def test_settings_projection(self):
        self.assertEqual(self.view['revision'], 7)
        self.assertEqual([a['name'] for a in self.view['accounts']], ['Field'])
        self.assertEqual(self.view['accounts'][0]['state'], 'reauth_required')
        self.assertEqual([len(self.view['tasks'][0][k]) for k in ('primary', 'backups')], [2, 1])
        for secret in ('credential_file', '/fake/credential', 'private-suffix', 'never-tested-for-vision'):
            self.assertNotIn(secret, json.dumps(self.view))

    def test_replace_preserves_policy_and_other_tasks(self):
        before = copy.deepcopy(self.config)
        selected = next(v['id'] for v in self.view['options'] if v['model'] == 'checked-d')
        self.assertTrue(change_backups(self.config, 'topo_extraction', [selected]))
        self.assertFalse(change_backups(self.config, 'topo_extraction', [selected]))
        expected = before['routing']['tasks']['topo_extraction']['fallbacks']
        expected[1] = {'model': 'checked-d', 'provider': 'openai', 'accessType': 'subscription', 'endpoint': None,
                       'accountPreferences': ['one'], 'reasoningSettings': {}}
        self.assertEqual(before, self.config)
        self.assertEqual(choice_key(self.policy['fallbacks'][1]), selected)

    def test_reject_primary_duplicate_and_unknown_choices_without_changes(self):
        before = copy.deepcopy(self.config)
        backup = self.view['tasks'][0]['backups'][0]
        for ids in [[choice_key(self.first)], [backup, backup], ['uncommissioned'], [''], [None]]:
            with self.assertRaises(ValueError):
                change_backups(self.config, 'topo_extraction', ids)
            self.assertEqual(self.config, before)


class SourceWithdrawalTests(unittest.IsolatedAsyncioTestCase):
    async def test_retired_source_returns_first_receipt_without_requeue_or_audit(self):
        from unittest.mock import Mock, AsyncMock, MagicMock, patch
        from uuid import UUID
        from rockingest_engine import api
        source = UUID('00000000-0000-4000-8000-000000000001')
        original = UUID('00000000-0000-4000-8000-000000000002')
        retry = '00000000-0000-4000-8000-000000000003'
        db = MagicMock()
        db.execute.side_effect = [Mock(fetchone=lambda: {'retired_at': '2026-11-26'}), Mock(fetchone=lambda: {'id': original})]
        connection = MagicMock()
        connection.__enter__.return_value = db
        request = Mock(json=AsyncMock(return_value={'requestId': retry, 'confirmSourceId': str(source)}))
        with patch.object(api, 'connect', return_value=connection), patch.object(api, 'audit') as audit:
            self.assertEqual(await api.retire_source(source, request), {'id': str(original), 'sourceId': str(source)})
            self.assertEqual(db.execute.call_count, 2)
            for call in db.execute.call_args_list:
                self.assertTrue(call.args[0].startswith('SELECT'))
            audit.assert_not_called()
