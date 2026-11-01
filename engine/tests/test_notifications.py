"""Sign-in notices: per-user channel choice, one notice per lost sign-in, best-effort delivery."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import unittest

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from rockingest_engine import connection_health as health, notifications
from rockingest_engine.db import connect, uid
import test_engine as fixtures


class NotificationTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def setUp(self):
        self.account = {'id': uid(), 'name': 'Claude Max', 'enabled': True, 'provider': 'anthropic',
                        'access_type': 'subscription', 'credential_file': '/private/fixture', 'capabilities': {}}
        self.user = uid()
        with connect() as db:
            db.execute('TRUNCATE connection_notifications, connection_notification_preferences')
            db.execute('''INSERT INTO settings(id,configuration) VALUES(1,%s)
                ON CONFLICT(id) DO UPDATE SET configuration=excluded.configuration''',
                       (Jsonb({'connections': [self.account], 'routing': {'tasks': {}}}),))

    def put(self, body, actor=None):
        request = SimpleNamespace(json=AsyncMock(return_value=body), headers={'x-engine-actor': actor or self.user})
        return asyncio.run(notifications.put_preference(self.account['id'], request))

    def test_each_user_chooses_channels_per_account(self):
        other = uid()
        self.assertEqual(self.put({'email': True, 'whatsapp': False}), {'email': True, 'whatsapp': False})
        self.assertEqual(self.put({'email': False, 'whatsapp': True}, other), {'email': False, 'whatsapp': True})
        request = SimpleNamespace(headers={'x-engine-actor': self.user})
        self.assertEqual(notifications.get_preference(self.account['id'], request), {'email': True, 'whatsapp': False})
        for invalid in ({'email': True}, {'email': 'yes', 'whatsapp': False}, {'email': True, 'whatsapp': True, 'sms': True}):
            with self.assertRaises(HTTPException):
                self.put(invalid)
        with self.assertRaises(HTTPException):
            asyncio.run(notifications.put_preference(uid(), SimpleNamespace(
                json=AsyncMock(return_value={'email': True, 'whatsapp': True}), headers={'x-engine-actor': self.user})))

    def test_a_lost_sign_in_sends_one_notice_per_subscriber_and_retries_failures(self):
        self.put({'email': True, 'whatsapp': True})
        silent = uid();self.put({'email': False, 'whatsapp': False}, silent)
        sent = []
        with connect() as db:
            self.assertEqual(notifications.enqueue_due(db), [])
            health.failed(db, self.account, 'agent_auth_revoked')
            self.assertEqual(len(notifications.enqueue_due(db)), 1)
            self.assertEqual(notifications.enqueue_due(db), [])  # one notice per lost sign-in
            notice = db.execute('SELECT * FROM connection_notifications').fetchone()
            self.assertEqual((str(notice['user_id']), sorted(notice['channels'])), (self.user, ['email', 'whatsapp']))

            def failing(target, item, account):
                raise RuntimeError('notify_http_503')
            self.assertEqual(notifications.deliver(db, failing), [])
            retry = db.execute('SELECT * FROM connection_notifications').fetchone()
            self.assertEqual((retry['attempts'], retry['last_error']), (1, 'notify_http_503'))
            self.assertGreater(retry['next_attempt_at'], retry['created_at'])
            db.execute('UPDATE connection_notifications SET next_attempt_at=now()')

            def working(target, item, account):
                sent.append((item['channels'], account['name']))
                return {'email': 'sent', 'whatsapp': 'sent'}
            self.assertEqual(notifications.deliver(db, working), [str(notice['id'])])
            self.assertEqual(notifications.deliver(db, working), [])
            self.assertEqual(len(sent), 1)
            # A later loss of the same sign-in is a new notice.
            db.execute("UPDATE connection_health SET state='available' WHERE connection_id=%s", (self.account['id'],))
            health.failed(db, self.account, 'agent_auth_expired')
            self.assertEqual(len(notifications.enqueue_due(db)), 1)
            db.rollback()

    def test_signing_in_before_delivery_cancels_the_notice(self):
        self.put({'email': True, 'whatsapp': False})
        with connect() as db:
            health.failed(db, self.account, 'agent_auth_revoked')
            notifications.enqueue_due(db)
            db.execute("UPDATE connection_health SET state='available' WHERE connection_id=%s", (self.account['id'],))
            self.assertEqual(notifications.deliver(db, lambda *a: self.fail('must not send')), [])
            self.assertIsNotNone(db.execute('SELECT cancelled_at FROM connection_notifications').fetchone()['cancelled_at'])
            db.rollback()

    def test_unconfigured_delivery_queues_without_sending_or_failing(self):
        self.put({'email': True, 'whatsapp': False})
        with connect() as db:
            health.failed(db, self.account, 'agent_auth_revoked')
            notifications.maintain(db)
            row = db.execute('SELECT * FROM connection_notifications').fetchone()
            self.assertEqual((row['attempts'], row['sent_at']), (0, None))
            db.rollback()


    def test_sender_presents_the_machine_token_and_sends_no_contact_details(self):
        import httpx, json
        from unittest.mock import patch
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={'email': 'sent', 'whatsapp': 'unverified'})
        real = httpx.Client
        target = {'url': 'http://platform-api:3200/internal/v1/notifications/provider-sign-in', 'token': 'fixture-token'}
        notice = {'id': uid(), 'user_id': self.user, 'channels': ['whatsapp', 'email']}
        with patch('httpx.Client', lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            outcome = notifications.send(target, notice, self.account)
        self.assertEqual(outcome, {'whatsapp': 'unverified', 'email': 'sent'})
        (call,) = seen
        self.assertEqual((call.headers['authorization'], call.headers['idempotency-key']), ('Bearer fixture-token', notice['id']))
        self.assertEqual(call.headers['user-agent'], 'rockingest-engine/1')
        self.assertEqual(json.loads(call.content), {'schemaVersion': 1, 'purpose': 'provider_sign_in_required',
            'app': 'rockingest', 'userId': self.user, 'channels': ['email', 'whatsapp'], 'providerName': 'Claude',
            'accountName': 'Claude Max'})
        # 503: a channel failed transiently on the platform side; the notice retries.
        with patch('httpx.Client', lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(503, json={})), **kw)):
            with self.assertRaisesRegex(RuntimeError, 'notify_http_503'):
                notifications.send(target, notice, self.account)

    def test_each_user_chooses_ai_agent_unavailable_channels(self):
        request = SimpleNamespace(json=AsyncMock(return_value={'email': False, 'whatsapp': True}), headers={'x-engine-actor': self.user})
        self.assertEqual(asyncio.run(notifications.put_workspace_preference(request)), {'email': False, 'whatsapp': True})
        self.assertEqual(notifications.get_workspace_preference(SimpleNamespace(headers={'x-engine-actor': uid()})),
                         {'email': False, 'whatsapp': False})
        with self.assertRaises(HTTPException):
            asyncio.run(notifications.put_workspace_preference(SimpleNamespace(
                json=AsyncMock(return_value={'email': True}), headers={'x-engine-actor': self.user})))

    def test_a_task_without_a_route_notifies_subscribers_once_per_routing_state(self):
        with connect() as db:
            db.execute('TRUNCATE route_gaps, agent_unavailable_notices, workspace_notification_preferences')
            db.execute("INSERT INTO workspace_notification_preferences(user_id,topic,email,whatsapp) VALUES(%s,'ai_agent_unavailable',true,false)",
                       (self.user,))
            db.execute("INSERT INTO workspace_notification_preferences(user_id,topic,email,whatsapp) VALUES(%s,'ai_agent_unavailable',false,false)",
                       (uid(),))
            self.assertFalse(notifications.record_route_gap(db, 'not_a_task'))
            self.assertTrue(notifications.record_route_gap(db, 'topo_extraction'))
            self.assertFalse(notifications.record_route_gap(db, 'topo_extraction'))  # same routing state
            digest = notifications.current_digest(db)
            self.assertEqual(len(notifications.enqueue_gaps(db, digest)), 1)
            self.assertEqual(notifications.enqueue_gaps(db, digest), [])
            sent = []
            def working(target, notice):
                sent.append((notice['task'], list(notice['channels'])))
                return {'email': 'sent'}
            self.assertEqual(len(notifications.deliver_gaps(db, digest, working)), 1)
            self.assertEqual(sent, [('topo_extraction', ['email'])])
            # A routing change cancels undelivered notices and allows a new one if the gap persists.
            notifications.record_route_gap(db, 'fact_correction')
            notifications.enqueue_gaps(db, digest)
            self.assertEqual(notifications.deliver_gaps(db, 'changed-routing', working), [])
            self.assertIsNotNone(db.execute("SELECT cancelled_at FROM agent_unavailable_notices WHERE task='fact_correction'").fetchone()['cancelled_at'])
            db.rollback()

    def test_gap_sender_sends_only_the_task(self):
        import httpx, json
        from unittest.mock import patch
        seen = []
        real = httpx.Client
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={'whatsapp': 'sent'})
        target = {'url': 'http://platform-api:3200/internal/v1/notifications/provider-sign-in', 'token': 'fixture-token'}
        notice = {'id': uid(), 'user_id': self.user, 'channels': ['whatsapp'], 'task': 'topo_verification'}
        with patch('httpx.Client', lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            self.assertEqual(notifications.send_gap(target, notice), {'whatsapp': 'sent'})
        self.assertEqual(json.loads(seen[0].content), {'schemaVersion': 1, 'purpose': 'ai_agent_unavailable', 'app': 'rockingest',
                                                        'userId': self.user, 'channels': ['whatsapp'], 'task': 'topo_verification'})

if __name__ == '__main__':
    unittest.main()
