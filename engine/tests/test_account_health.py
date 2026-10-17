import io
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from climbing_ingest_worker import agent_catalog
from rockingest_engine import account_health


class AccountHealthTests(unittest.TestCase):
    def test_working_account_precedes_preferred_account_with_expired_quota_failure(self):
        accounts = [{'id': 'preferred'}, {'id': 'working'}]
        states = [{'key': 'provider:preferred', 'seconds': 0, 'reason': 'subscription_rate_limited'}]
        self.assertEqual(account_health.available_accounts(accounts, ['preferred'], states), list(reversed(accounts)))

    def test_existing_preferences_are_preserved_between_working_accounts(self):
        accounts = [{'id': 'one'}, {'id': 'two'}, {'id': 'three'}]
        self.assertEqual(account_health.available_accounts(accounts, ['three', 'two'], []),
                         [accounts[2], accounts[1], accounts[0]])

    def test_expired_quota_account_can_recover_when_it_is_the_available_option(self):
        accounts = [{'id': 'one'}, {'id': 'two'}]
        states = [{'key': 'provider:one', 'seconds': 0, 'reason': 'subscription_rate_limited'},
                  {'key': 'provider:two', 'seconds': 900, 'reason': 'subscription_rate_limited'}]
        self.assertEqual(account_health.available_accounts(accounts, ['two'], states), [accounts[0]])
        states[0]['seconds'] = 10
        self.assertEqual(account_health.available_accounts(accounts, [], states), [])

    def test_provider_reset_preserves_the_longest_exhausted_window(self):
        result = {'rateLimits': {'primary': {'usedPercent': 100, 'resetsAt': 1500},
                                 'secondary': {'usedPercent': 100, 'resetsAt': 501000}}}
        self.assertEqual(account_health.exhausted_reset_delay(result, now=1000), 500001)

    def test_unexhausted_and_unrelated_buckets_do_not_delay_the_account(self):
        result = {'rateLimits': {'primary': {'usedPercent': 80, 'resetsAt': 2000}},
                  'rateLimitsByLimitId': {'unrelated': {'primary': {'usedPercent': 100, 'resetsAt': 5000}}}}
        self.assertEqual(account_health.exhausted_reset_delay(result, now=1000), 0)
        self.assertEqual(account_health.exhausted_reset_delay({'rateLimitsByLimitId': {
            'codex': {'secondary': {'usedPercent': 100, 'resetsAt': 2000}}}}, now=1000), 1001)

    def test_malformed_past_and_unbounded_reset_values_are_not_authority(self):
        for window in ({'usedPercent': True, 'resetsAt': 2000},
                       {'usedPercent': 100, 'resetsAt': '2000'},
                       {'usedPercent': float('nan'), 'resetsAt': 2000},
                       {'usedPercent': 100, 'resetsAt': float('inf')},
                       {'usedPercent': 100, 'resetsAt': 999},
                       {'usedPercent': 100, 'resetsAt': 999999999}):
            with self.subTest(window=window):
                self.assertEqual(account_health.exhausted_reset_delay({'rateLimits': {'primary': window}}, now=1000), 0)

    def test_existing_retry_hints_and_other_providers_do_not_start_metadata_clients(self):
        account = {'provider': 'openai', 'access_type': 'subscription', 'credential_file': '/private/fixture'}
        with patch.object(account_health, 'openai_subscription_rate_limits') as read:
            self.assertEqual(account_health.provider_retry_delay(account, 'subscription_rate_limited', 7200), 7200)
            self.assertEqual(account_health.provider_retry_delay(account, 'agent_timeout'), 0)
            self.assertEqual(account_health.provider_retry_delay({**account, 'access_type': 'api'}, 'api_rate_limited'), 0)
            read.assert_not_called()

    def test_metadata_failure_preserves_the_original_failure_and_fallback(self):
        account = {'provider': 'openai', 'access_type': 'subscription', 'credential_file': '/private/fixture'}
        with patch.object(account_health, 'openai_subscription_rate_limits', side_effect=RuntimeError('metadata_unavailable')):
            self.assertEqual(account_health.provider_retry_delay(account, 'subscription_rate_limited'), 0)

    def test_provider_quota_read_preserves_the_structured_reset(self):
        account = {'provider': 'openai', 'access_type': 'subscription', 'credential_file': '/private/fixture'}
        result = {'rateLimits': {'secondary': {'usedPercent': 100, 'resetsAt': 501000}}}
        with patch.object(account_health, 'openai_subscription_rate_limits', return_value=result) as read, \
                patch.object(account_health.time, 'time', return_value=1000):
            self.assertEqual(account_health.provider_retry_delay(account, 'subscription_rate_limited'), 500001)
            read.assert_called_once_with('/private/fixture')

    def test_long_account_cooldown_does_not_delay_work_with_a_working_alternative(self):
        states = [{'key': 'provider:exhausted', 'seconds': 500000}]
        self.assertEqual(account_health.work_retry_delay(['exhausted', 'working'], states), 1)
        self.assertEqual(account_health.work_retry_delay(['exhausted'], states), 500000)
        self.assertEqual(account_health.work_retry_delay(['exhausted', 'other'],
            states+[{'key': 'provider:other', 'seconds': 900}]), 900)

    def protocol(self, operation):
        quota = {'rateLimits': {'primary': {'usedPercent': 100, 'resetsAt': 2000000000}}}
        responses = [{'id': 1, 'result': {}},
                     {'id': 101, 'result': quota} if operation == 'limits' else
                     {'id': 2, 'result': {'data': [{'model': 'fixture-model'}], 'nextCursor': None}}]
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b''.join(json.dumps(r).encode()+b'\n' for r in responses)); os.close(write_fd)
        error_fd, error_writer = os.pipe(); os.close(error_writer)

        class Input(io.BytesIO):
            def close(self):
                self.sent = self.getvalue()
                super().close()

        process = Mock(stdin=Input(), stdout=os.fdopen(read_fd, 'rb'), stderr=os.fdopen(error_fd, 'rb'))
        process.poll.return_value = 0
        with patch.object(agent_catalog, 'stage_codex_home', return_value={}), \
                patch.object(agent_catalog.subprocess, 'Popen', return_value=process), \
                patch.object(agent_catalog, 'require_child_uid_reaped'), \
                patch.object(agent_catalog, 'synchronize_refreshed_codex_auth'):
            value = (agent_catalog.openai_subscription_rate_limits('/private/fixture') if operation == 'limits' else
                     agent_catalog.openai_subscription_catalog('/private/fixture'))
        return value, [json.loads(line)['method'] for line in process.stdin.sent.splitlines()]

    def test_quota_protocol_has_no_model_listing_thread_or_inference_turn(self):
        value, methods = self.protocol('limits')
        self.assertEqual(value['rateLimits']['primary']['usedPercent'], 100)
        self.assertEqual(methods, ['initialize', 'initialized', 'account/rateLimits/read'])

    def test_legacy_quota_refresh_is_durable_once_per_failure_and_respects_hold(self):
        from rockingest_engine import accounts
        connection = {'id': 'fixture', 'provider': 'openai', 'access_type': 'subscription',
                      'enabled': True, 'credential_file': '/private/fixture', 'capabilities': {}}
        row = {'paused': False, 'configuration': {'connections': [connection]}}
        until = datetime(2026, 1, 1, tzinfo=timezone.utc)
        recorded = False

        def execute(sql, *args):
            if 'FROM settings' in sql:
                return Mock(fetchone=Mock(return_value=row))
            if 'FROM cooldowns' in sql:
                return Mock(fetchall=Mock(return_value=[{'key': 'provider:fixture', 'until_at': until}]))
            return Mock(fetchone=Mock(return_value={'exists': True} if recorded else None))

        db = Mock(); db.execute.side_effect = execute
        with patch.object(accounts, 'task', return_value='metadata-job') as schedule:
            self.assertEqual(account_health.schedule_quota_refresh(db), ['metadata-job'])
            self.assertEqual(schedule.call_args.args[2], 'quota')
            recorded = True
            self.assertEqual(account_health.schedule_quota_refresh(db), [])
            row['paused'] = True
            self.assertEqual(account_health.schedule_quota_refresh(db), [])
            schedule.assert_called_once()

    def test_existing_catalog_protocol_still_lists_models(self):
        value, methods = self.protocol('catalog')
        self.assertEqual(value[0]['model'], 'fixture-model')
        self.assertEqual(methods, ['initialize', 'initialized', 'model/list'])

    def test_success_cannot_clear_a_concurrent_future_cooldown_or_another_account(self):
        from rockingest_engine.db import connect
        with connect() as db:
            # A session-private namespace prevents this test from resolving any
            # production table, even if its unqualified SQL were changed.
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE cooldowns(key text PRIMARY KEY,until_at timestamptz,reason text) ON COMMIT DROP')
            db.execute("""INSERT INTO cooldowns VALUES
                ('provider:expired',now()-interval '1 minute','subscription_rate_limited'),
                ('provider:concurrent',now()+interval '1 hour','subscription_rate_limited'),
                ('provider:unrelated',now()-interval '1 minute','subscription_rate_limited'),
                ('provider:other-error',now()-interval '1 minute','agent_auth_invalid')""")
            for key in ('expired', 'concurrent', 'other-error'):
                account_health.record_success(db, key)
            remaining = db.execute('SELECT key FROM cooldowns ORDER BY key').fetchall()
            self.assertEqual([r['key'] for r in remaining],
                             ['provider:concurrent', 'provider:other-error', 'provider:unrelated'])
            account = {'id': 'unrelated', 'capabilities': {'credentialFingerprintSuffix': 'aabbccdd'}}
            until = db.execute("SELECT until_at FROM cooldowns WHERE key='provider:unrelated'").fetchone()['until_at']
            body = {'cooldownUntil': until.isoformat(), 'credentialFingerprintSuffix': 'aabbccdd'}
            snapshot = {'rateLimits': {'secondary': {'usedPercent': 100, 'resetsAt': account_health.time.time()+7200}}}
            account_health.apply_quota_snapshot(db, account, body, snapshot)
            extended = db.execute("SELECT until_at FROM cooldowns WHERE key='provider:unrelated'").fetchone()['until_at']
            self.assertGreater((extended-until).total_seconds(), 7200)
            # A stale response cannot replace a newer native-failure deadline.
            account_health.apply_quota_snapshot(db, account, body, snapshot)
            self.assertEqual(db.execute("SELECT until_at FROM cooldowns WHERE key='provider:unrelated'").fetchone()['until_at'], extended)
            db.rollback()
