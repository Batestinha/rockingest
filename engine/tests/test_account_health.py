import io
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from climbing_ingest_worker import agent_catalog
from rockingest_engine import account_health, provider


class AccountHealthTests(unittest.TestCase):
    def test_repeat_requires_a_distinct_normally_eligible_route(self):
        claude = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription',
                  'enabled': True, 'credential_file': '/private/claude/token'}
        grok = {'id': 'grok', 'provider': 'xai', 'access_type': 'subscription',
                'enabled': True, 'credential_file': '/private/grok/token'}
        primary = {'provider': 'anthropic', 'accessType': 'subscription', 'model': 'fixture'}
        fallback = {'provider': 'xai', 'accessType': 'subscription', 'model': 'fixture'}
        settings = {'configuration': {'connections': [claude, grok], 'routing': {'tasks': {
            'topo_verification': {'primary': primary, 'fallbacks': [fallback]}}}}}
        row = {'attempt': 0, 'work_id': 'work', 'task': 'topo_verification', 'unit_id': 'work',
               'version_id': 'version', 'quality_first': False, 'needs_vision': False,
               'route_offset': 0, 'health_probe': None, 'pinned': None}
        db = Mock()
        db.execute.return_value.fetchone.return_value = row
        from rockingest_engine import model_learning, provider_admission
        with patch.object(model_learning, 'decorate') as decorate, \
             patch.object(provider_admission, 'limits', return_value=[]):
            self.assertTrue(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            settings['configuration']['connections'][1]['enabled'] = False
            self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            settings['configuration']['connections'][1]['enabled'] = True
            with patch.object(provider_admission, 'limits', return_value=[
                    {'key': 'provider:grok', 'seconds': 900, 'reason': 'subscription_rate_limited'}]):
                self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            with patch.object(provider_admission, 'limits', return_value=[
                    {'key': provider_admission.route_key(grok, fallback), 'seconds': 900,
                     'reason': 'agent_model_unavailable'}]):
                self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            def only_claude(_db, _configuration, requests):
                requests[0]['_adaptive_choices'] = [primary]
            decorate.side_effect = only_claude
            self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            def both_routes(_db, _configuration, requests):
                requests[0]['_adaptive_choices'] = [primary, fallback]
            decorate.side_effect = both_routes
            self.assertTrue(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            decorate.side_effect = None
            settings['configuration']['connections'][1]['credential_file'] = '/private/claude/other-token'
            self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            settings['configuration']['connections'][1]['credential_file'] = '/private/grok/token'
            settings['configuration']['routing']['tasks']['topo_verification']['primaryCount'] = 2
            self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            grok['capabilities'] = {'testedModels': ['fixture']}
            self.assertTrue(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))
            row['health_probe'] = {'connectionId': 'claude'}
            self.assertFalse(provider.has_eligible_alternative(db, settings, 'topo_verification', 'work', claude))

    def test_repeated_short_claude_limit_paces_only_that_account(self):
        account = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription'}
        db = Mock()
        db.execute.return_value.fetchone.side_effect = [None, {'recent': False}, {'recent': True}]
        for expected in (0, 60, 600):
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 0 if expected == 0 else 60,
                other_route=lambda: True), expected)
        self.assertEqual(db.execute.call_count, 6)
        self.assertEqual([call.args[1][0] for call in db.execute.call_args_list],
                         ['subscription-limit:claude', 'provider:claude'] * 3)
        self.assertTrue(all(call.args[1][1] == account_health.ANTHROPIC_HINTLESS_REASON
                            for call in db.execute.call_args_list[1::2]))
        self.assertEqual(account_health.work_retry_delay(['claude', 'grok'],
            [{'key': 'provider:claude', 'seconds': 600}]), 1)

    def test_no_native_hint_is_not_a_reason_to_idle_the_sole_route(self):
        account = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription'}
        db = Mock()
        db.execute.return_value.fetchone.return_value = {'recent': True}
        self.assertEqual(account_health.repeated_subscription_limit_delay(
            db, account, 'subscription_rate_limited', 60, other_route=lambda: False), 60)
        self.assertEqual(account_health.repeated_subscription_limit_delay(
            db, account, 'subscription_rate_limited', 75, native_hint=True,
            other_route=lambda: True), 75)
        self.assertEqual(db.execute.call_count, 2)

    def test_reported_long_reset_and_other_failures_keep_their_delay(self):
        account = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription'}
        db = Mock()
        for connection, code, delay in ((account, 'subscription_rate_limited', 900),
            (account, 'agent_timeout', 60),
            ({**account, 'provider': 'xai'}, 'subscription_rate_limited', 60),
            ({**account, 'access_type': 'api'}, 'subscription_rate_limited', 60)):
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, connection, code, delay, other_route=lambda: True), delay)
        db.execute.assert_not_called()

    def test_repeat_limit_uses_durable_account_key_across_retry_gap(self):
        from rockingest_engine.db import connect
        account = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription'}
        with connect() as db:
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE cooldowns(key text PRIMARY KEY, until_at timestamptz, reason text) ON COMMIT DROP')
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 60, other_route=lambda: True), 60)
            db.execute('INSERT INTO cooldowns VALUES(%s,now()-interval \'4 minutes\',%s)',
                       ('provider:claude', account_health.ANTHROPIC_HINTLESS_REASON))
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 60, other_route=lambda: True), 600)
            db.execute("UPDATE cooldowns SET until_at=now()-interval '16 minutes'")
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 60, other_route=lambda: True), 60)
            db.execute("UPDATE cooldowns SET until_at=now()-interval '4 minutes', reason='agent_timeout'")
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 60, other_route=lambda: True), 60)
            db.execute("UPDATE cooldowns SET reason='subscription_rate_limited'")
            self.assertEqual(account_health.repeated_subscription_limit_delay(
                db, account, 'subscription_rate_limited', 60, other_route=lambda: True), 60,
                'a prior hinted or pre-upgrade limit is not evidence of a repeated hintless failure')
            db.rollback()

    def test_simultaneous_workers_serialize_first_and_repeat_refusals(self):
        from rockingest_engine.db import connect
        account = {'id': 'claude', 'provider': 'anthropic', 'access_type': 'subscription'}
        schema = 'test_anthropic_limit_' + uuid4().hex
        with connect() as db:
            db.execute('CREATE SCHEMA ' + schema)
            db.execute('CREATE TABLE ' + schema + '.cooldowns(key text PRIMARY KEY, until_at timestamptz, reason text)')
        start = Barrier(2)
        def refuse():
            with connect() as db:
                db.execute('SET LOCAL search_path=' + schema)
                start.wait(timeout=5)
                delay = account_health.repeated_subscription_limit_delay(
                    db, account, 'subscription_rate_limited', 60, other_route=lambda: True)
                db.execute('''INSERT INTO cooldowns VALUES(%s,now()+make_interval(secs=>%s),%s)
                    ON CONFLICT(key) DO UPDATE SET until_at=greatest(cooldowns.until_at,excluded.until_at)''',
                    ('provider:claude', delay, account_health.ANTHROPIC_HINTLESS_REASON))
                return delay
        try:
            with ThreadPoolExecutor(max_workers=2) as workers:
                self.assertEqual(sorted(workers.map(lambda _: refuse(), range(2))), [60, 600])
        finally:
            with connect() as db:
                db.execute('DROP SCHEMA ' + schema + ' CASCADE')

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

    def test_other_failures_and_providers_do_not_start_metadata_clients(self):
        account = {'provider': 'openai', 'access_type': 'subscription', 'credential_file': '/private/fixture'}
        with patch.object(account_health, 'openai_subscription_rate_limits') as read:
            self.assertEqual(account_health.provider_retry_delay(account, 'agent_timeout'), 0)
            self.assertEqual(account_health.provider_retry_delay({**account, 'access_type': 'api'}, 'api_rate_limited'), 0)
            read.assert_not_called()

    ACCOUNT = {'id': 'fixture-account', 'provider': 'openai', 'access_type': 'subscription', 'credential_file': '/private/fixture'}

    def exhausted(self, wait=7200, credits=1, used=100):
        return {'rateLimits': {'primary': {'usedPercent': used, 'resetsAt': time.time() + wait}},
                'rateLimitResetCredits': {'availableCount': credits}}

    def redeeming(self, snapshot, outcome='reset'):
        return (patch.object(account_health, 'openai_subscription_rate_limits', return_value=snapshot),
                patch.object(account_health, 'openai_redeem_usage_reset', return_value=outcome), patch.object(account_health, 'connect'))

    def test_exhausted_allowance_spends_a_banked_reset_and_retries_soon(self):
        read, redeem, _ = self.redeeming(self.exhausted())
        with read, redeem as spend, _:
            self.assertEqual(account_health.provider_retry_delay(self.ACCOUNT, 'subscription_rate_limited', 7200), 0)
        spend.assert_called_once()

    def test_a_reset_is_kept_unless_the_allowance_is_really_gone_for_a_while(self):
        for label, snapshot in (('throttled with room left', self.exhausted(used=40)), ('back soon', self.exhausted(wait=600)), ('no resets', self.exhausted(credits=0))):
            with self.subTest(label):
                read, redeem, _ = self.redeeming(snapshot)
                with read, redeem as spend, _:
                    account_health.provider_retry_delay(self.ACCOUNT, 'subscription_rate_limited')
                spend.assert_not_called()

    def test_the_same_exhaustion_never_gets_a_second_key(self):
        snapshot = self.exhausted()
        read, redeem, _ = self.redeeming(snapshot, 'alreadyRedeemed')
        with read, redeem as spend, _:
            self.assertTrue(account_health.redeem_usage_reset(self.ACCOUNT, snapshot))
            self.assertTrue(account_health.redeem_usage_reset(self.ACCOUNT, snapshot))
        self.assertEqual(spend.call_args_list[0], spend.call_args_list[1])

    def test_a_failed_redeem_keeps_waiting_for_the_normal_reset(self):
        read, redeem, _ = self.redeeming(self.exhausted(), 'noCredit')
        with read, redeem, _:
            self.assertGreater(account_health.provider_retry_delay(self.ACCOUNT, 'subscription_rate_limited'), 7000)
        read, redeem, _ = self.redeeming(self.exhausted())
        with read, patch.object(account_health, 'openai_redeem_usage_reset', side_effect=RuntimeError('unavailable')):
            self.assertEqual(account_health.provider_retry_delay(self.ACCOUNT, 'subscription_rate_limited', 7200), 7200)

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

    def test_reopening_requires_explicit_capacity_and_every_reported_bucket(self):
        available = {'ordinaryUsageAllowed': True,
                     'rateLimits': {'primary': {'usedPercent': 0}}}
        self.assertTrue(account_health.quota_restored(available))
        for snapshot in ({}, {'rateLimits': available['rateLimits']},
                         {**available, 'ordinaryUsageAllowed': False},
                         {**available, 'rateLimits': {}},
                         {**available, 'rateLimitsByLimitId': {'other': {'primary': {'usedPercent': 100}}}},
                         {**available, 'rateLimits': {'primary': {'usedPercent': float('nan')}}},
                         {**available, 'rateLimits': {'primary': {'usedPercent': True}}},
                         {**available, 'rateLimits': {'primary': {'usedPercent': 0}, 'spendControlReached': True}},
                         {**available, 'rateLimits': {'primary': {'usedPercent': 0}, 'rateLimitReachedType': 'weekly'}}):
            with self.subTest(snapshot=snapshot):
                self.assertFalse(account_health.quota_restored(snapshot))

    def test_future_cooldown_is_rechecked_without_duplicate_pending_metadata_jobs(self):
        from rockingest_engine import accounts
        from rockingest_engine.db import connect, uid
        from psycopg.types.json import Jsonb
        with connect() as db:
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE settings(id int,paused boolean,configuration jsonb) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE cooldowns(key text,until_at timestamptz,reason text) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE account_tasks(connection_id text,kind text,input jsonb,state text,created_at timestamptz) ON COMMIT DROP')
            account = {'id': uid(), 'provider': 'openai', 'access_type': 'subscription', 'enabled': True,
                       'credential_file': '/private/fixture', 'capabilities': {'credentialFingerprintSuffix': 'one'}}
            db.execute('INSERT INTO settings VALUES(1,false,%s)', (Jsonb({'connections': [account]}),))
            db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '6 days','subscription_rate_limited')",
                       ('provider:' + account['id'],))
            def schedule(db, identifier, kind, body):
                db.execute("INSERT INTO account_tasks VALUES(%s,%s,%s,'queued',now())", (identifier, kind, Jsonb(body)))
                return 'metadata-task'
            with patch.object(accounts, 'task', side_effect=schedule) as enqueue:
                self.assertEqual(account_health.schedule_quota_refresh(db), ['metadata-task'])
                self.assertEqual(account_health.schedule_quota_refresh(db), [])
                db.execute("UPDATE account_tasks SET state='succeeded',created_at=now()-interval '4 minutes'")
                db.execute("UPDATE cooldowns SET until_at=until_at+interval '1 second'")
                self.assertEqual(account_health.schedule_quota_refresh(db), [])
                db.execute("UPDATE account_tasks SET created_at=now()-interval '6 minutes'")
                self.assertEqual(account_health.schedule_quota_refresh(db), ['metadata-task'])
                db.execute('UPDATE settings SET paused=true')
                self.assertEqual(account_health.schedule_quota_refresh(db), [])
                self.assertEqual(enqueue.call_count, 2)
            db.rollback()

    def test_restored_capacity_releases_only_native_retry_waits_on_compatible_current_routes(self):
        from rockingest_engine.db import connect, uid
        from psycopg.types.json import Jsonb
        with connect() as db:
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE settings(id int,configuration jsonb) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE cooldowns(key text,until_at timestamptz,reason text) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE sources(id uuid,retired_at timestamptz) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE versions(id uuid,source_id uuid,current boolean) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE units(id uuid,version_id uuid,kind text,receipt jsonb,error_code text,workflow_id text,attempt int,ordinal int,retry_at timestamptz) ON COMMIT DROP')
            account = {'id': uid(), 'provider': 'openai', 'access_type': 'subscription', 'enabled': True,
                       'credential_file': '/private/fixture', 'capabilities': {'credentialFingerprintSuffix': 'one'}}
            choice = {'provider': 'openai', 'accessType': 'subscription', 'model': 'fixture'}
            config = {'connections': [account], 'routing': {'tasks': {'fact_correction': {'primary': choice},
                       'topo_verification': {'primary': {**choice, 'provider': 'anthropic'}}}}}
            db.execute('INSERT INTO settings VALUES(1,%s)', (Jsonb(config),))
            source, current, old = uid(), uid(), uid()
            db.execute('INSERT INTO sources VALUES(%s,NULL)', (source,))
            db.execute('INSERT INTO versions VALUES(%s,%s,true),(%s,%s,false)', (current, source, old, source))
            identifiers = [uid() for _ in range(7)]
            for ordinal, identifier in enumerate(identifiers):
                db.execute("""INSERT INTO units VALUES(%s,%s,%s,%s,%s,%s,4,%s,now()+interval '1 hour')""",
                    (identifier, old if ordinal == 4 else current,
                     'review_interpretation' if ordinal == 1 else 'repair_interpretation',
                     Jsonb({'complete': True}) if ordinal == 3 else None,
                     'processing_error' if ordinal == 2 else 'provider_rate_limited',
                     'active-paid-work' if ordinal == 5 else f'retry:{identifier}:4', ordinal))
            until = db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '6 days','subscription_rate_limited') RETURNING until_at",
                               ('provider:' + account['id'],)).fetchone()['until_at']
            revision = db.execute('SELECT xmin::text revision FROM cooldowns').fetchone()['revision']
            body = {'cooldownUntil': until.isoformat(), 'cooldownRevision': revision, 'credentialFingerprintSuffix': 'one'}
            snapshot = {'ordinaryUsageAllowed': True, 'rateLimits': {'primary': {'usedPercent': 0}}}
            account_health.apply_quota_snapshot(db, account, {**body, 'credentialFingerprintSuffix': 'stale'}, snapshot)
            self.assertEqual(db.execute('SELECT count(*) n FROM cooldowns').fetchone()['n'], 1)
            account_health.apply_quota_snapshot(db, account, {**body, 'cooldownRevision': '0'}, snapshot)
            self.assertEqual(db.execute('SELECT count(*) n FROM cooldowns').fetchone()['n'], 1)
            # A newer native failure cannot be cleared by an older metadata job.
            db.execute("UPDATE cooldowns SET until_at=until_at+interval '1 minute'")
            account_health.apply_quota_snapshot(db, account, body, snapshot)
            self.assertEqual(db.execute('SELECT count(*) n FROM cooldowns').fetchone()['n'], 1)
            db.execute('UPDATE cooldowns SET until_at=%s', (until,))
            account_health.apply_quota_snapshot(db, account, body, snapshot)
            self.assertEqual(db.execute('SELECT count(*) n FROM cooldowns').fetchone()['n'], 0)
            rows = db.execute('SELECT * FROM units ORDER BY ordinal').fetchall()
            for ordinal, row in enumerate(rows):
                self.assertEqual(row['attempt'], 4, 'No fabricated attempt or lost durable attempt')
                self.assertEqual(row['error_code'], 'processing_error' if ordinal == 2 else 'provider_rate_limited')
                if ordinal in (0, 6):
                    self.assertIsNone(row['workflow_id']);self.assertIsNone(row['retry_at'])
                else:
                    self.assertIsNotNone(row['workflow_id']);self.assertIsNotNone(row['retry_at'])
            db.rollback()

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
                return Mock(fetchall=Mock(return_value=[{'key': 'provider:fixture', 'until_at': until, 'cooldown_revision': '1'}]))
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
