"""Real database/credential leases: waiting must never become a paid failure."""
import copy
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb
from rockingest_engine import provider, provider_admission as admission, connection_health, timing
from rockingest_engine.db import connect, uid, add_unit
from climbing_ingest_worker.agent_runtime import credential_lock, subscription_slot
import test_engine as fixtures


class AdmissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # These tests take the real cross-container credential leases, which only
        # accept root-owned 0400 lock files (agent_runtime.credential_lock), as the
        # production engine runs as 0:0. Under the image's default 62005 user every
        # test would fail with agent_credential_permissions; say why instead.
        if os.geteuid() != 0:
            raise AssertionError('test_provider_admission needs the production engine user: run the test container with --user 0:0')
        fixtures.PersistenceTests.setUpClass.__func__(cls)

    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.account = {'id':uid(), 'enabled':True, 'provider':'xai', 'access_type':'subscription',
                        'credential_file':str(self.directory/'credentials.json'), 'capabilities':{'testedModels':['fixture']}}
        self.choice = {'provider':'xai', 'accessType':'subscription', 'model':'fixture', 'reasoningSettings':{}}
        self.settings = {'revision':1, 'configuration':{'connections':[self.account], 'routing':{'tasks':{
            task:{'primary':self.choice, 'fallbacks':[]} for task in ('topo_extraction','topo_verification','parser_repair')}}}}
        with connect() as db:
            db.execute('TRUNCATE provider_admissions')
        # Saved for admission, and put back afterwards: later modules share the row.
        fixtures.save_settings(self, self.settings)
        self.addCleanup(self.clear_requests)

    def clear_requests(self):
        with connect() as db:db.execute('TRUNCATE provider_admissions')

    def unit(self,kind='understand'):
        source,version=uid(),uid()
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Admission fixture')",(source,uid()))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)',(version,source))
            work=add_unit(db,version,kind,uid(),{'rootId':uid(),'lane':'parser_improvement' if kind.startswith('parser_') else 'advance'})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        return unit

    def test_source_preparation_keeps_inference_out_of_the_queue_until_resume(self):
        from rockingest_engine import db as engine_db
        unit = self.unit('extract')
        with connect() as db, db.transaction(force_rollback=True), \
                patch('rockingest_engine.inference_admission.dispatch_paused', return_value=None), \
                patch('rockingest_engine.source_inference_order.blocked', return_value=False), \
                patch.object(engine_db, '_dispatch_media', wraps=engine_db._dispatch_media) as media:
            capture = add_unit(db, unit['version_id'], 'capture', uid(), {'url': 'https://example.org/fixture'})
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            engine_db.dispatch_units(db, unit['version_id'], v2=False, ordering=False)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (capture,)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (unit['id'],)).fetchone()['workflow_id'])
            media.assert_not_called()
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            engine_db.dispatch_units(db, unit['version_id'], v2=False, ordering=False)
            media.assert_called_once()
            ticket = db.execute('SELECT q.queue_name,u.attempt FROM units u JOIN dbos.workflow_status q '
                                'ON q.workflow_uuid=u.workflow_id WHERE u.id=%s', (unit['id'],)).fetchone()
            self.assertEqual(ticket, {'queue_name': 'inference', 'attempt': 0})

    def test_a_dispatched_reading_parks_once_without_preparing_the_paused_source(self):
        from rockingest_engine import workflows, db as engine_db
        unit = self.unit('extract')
        identifier = str(unit['id'])
        with connect() as db:
            ticket = f'unit:{identifier}:0'
            db.execute("UPDATE units SET workflow_id=%s,last_execution_error='agent_incomplete_output' WHERE id=%s",
                       (ticket, identifier))
            db.execute('UPDATE settings SET paused=true WHERE id=1')
        with patch.object(workflows, 'perform') as perform, patch.object(workflows, 'schedule_next') as prepare, \
                patch.object(workflows, 'lock_work_unit', wraps=workflows.lock_work_unit) as lock:
            self.assertEqual(workflows.attempt_unit(identifier, 0)['waiting'], 'administrative_pause')
            self.assertEqual(workflows.attempt_unit(identifier, 0), {'alreadyCommitted': True})
            perform.assert_not_called()
            prepare.assert_not_called()
            lock.assert_not_called()
        with connect() as db:
            row = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((row['attempt'], row['workflow_id'], row['retry_at'], row['receipt']), (1, None, None, None))
            self.assertEqual((row['error_code'], row['last_execution_error'], row['input']),
                             ('administrative_pause', 'agent_incomplete_output', unit['input']))
            self.assertFalse(db.execute('SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                        (f'retry:{identifier}:1',)).fetchone())
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            with patch('rockingest_engine.source_inference_order.blocked', return_value=False), \
                    patch('rockingest_engine.inference_admission.dispatch_paused', return_value=None):
                engine_db.dispatch_units(db, unit['version_id'], v2=False, ordering=False)
            self.assertEqual(db.execute('SELECT workflow_id FROM units WHERE id=%s', (identifier,)).fetchone()['workflow_id'],
                             f'unit:{identifier}:1')

    def test_an_existing_pause_retry_releases_only_its_own_ticket(self):
        from rockingest_engine import workflows
        unit = self.unit('climb_assess')
        identifier = str(unit['id'])
        ticket = f'retry:{identifier}:7'
        with connect() as db:
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            db.execute("UPDATE units SET attempt=7,error_code='administrative_pause',workflow_id=%s,retry_at=now() WHERE id=%s",
                       (ticket, identifier))
        with patch.object(workflows, 'schedule_next') as prepare:
            workflows.retry_once(identifier, 7, 1)
            with connect() as db:
                self.assertEqual(db.execute('SELECT workflow_id FROM units WHERE id=%s', (identifier,)).fetchone()['workflow_id'], ticket)
            with patch.object(workflows, 'lock_work_unit', wraps=workflows.lock_work_unit) as lock:
                workflows.retry_once(identifier, 7)
                lock.assert_not_called()
            prepare.assert_not_called()
        with connect() as db:
            row = db.execute('SELECT attempt,workflow_id,retry_at,receipt,input FROM units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row, {'attempt': 7, 'workflow_id': None, 'retry_at': None, 'receipt': None, 'input': unit['input']})

    def test_quota_refusal_parks_before_source_preparation_only_when_the_unit_has_no_native_history(self):
        from rockingest_engine import workflows
        cooldown = 'provider:' + self.account['id']
        with connect() as db:
            db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '5 minutes','subscription_rate_limited')",
                       (cooldown,))

        def refuse(unit, source, version):
            with connect() as db:
                db.autocommit = True
                with admission.reserve(db, 'topo_verification', unit['id'], 0, self.settings, needs_vision=True):
                    self.fail('The only assigned account is cooling down')

        try:
            for paid_history in (False, True):
                with self.subTest(paid_history=paid_history):
                    unit = self.unit('review_interpretation')
                    identifier = str(unit['id'])
                    dispatch = f'unit:{identifier}:0'
                    retry = f'retry:{identifier}:1'
                    with connect() as db:
                        db.execute("UPDATE units SET workflow_id=%s,last_execution_error='agent_timeout' WHERE id=%s",
                                   (dispatch, identifier))
                        if paid_history:
                            db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,
                                model,settings_revision,reasoning_settings,prompt_sha256,state)
                                VALUES(%s,%s,0,'topo_verification',%s,'xai','fixture',1,'{}','fixture','failed')""",
                                (uid(), identifier, self.account['id']))

                    take_source_lock = workflows.lock_work_unit
                    def check_lock_order(db, unit_id):
                        with connect() as observer:
                            observer.execute('SELECT id FROM units WHERE id=%s FOR UPDATE NOWAIT', (unit_id,))
                        return take_source_lock(db, unit_id)

                    with ExitStack() as stack:
                        if not paid_history:
                            assembly = stack.enter_context(connect())
                            assembly.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (unit['version_id'],))
                        stack.enter_context(patch.object(workflows, 'VERSION_LOCK_STEP_SECONDS', 1))
                        stack.enter_context(patch.object(workflows, 'VERSION_LOCK_PATIENCE_SECONDS', 1))
                        stack.enter_context(patch('rockingest_engine.source_inference_order.admitted_at_dispatch', return_value=True))
                        perform = stack.enter_context(patch.object(workflows, 'perform', side_effect=refuse))
                        lock = stack.enter_context(patch.object(workflows, 'lock_work_unit', side_effect=check_lock_order))
                        prepare = stack.enter_context(patch.object(workflows, 'schedule_next'))
                        self.assertEqual(workflows.attempt_unit(identifier, 0)['waiting'], 'provider_rate_limited')
                        self.assertEqual(workflows.attempt_unit(identifier, 0), {'alreadyCommitted': True})
                        perform.assert_called_once()
                        self.assertEqual((lock.call_count, prepare.call_count), (int(paid_history), int(paid_history)))

                    with connect() as db:
                        row = db.execute('SELECT attempt,workflow_id,receipt,last_execution_error FROM units WHERE id=%s',
                                         (identifier,)).fetchone()
                        key = retry if paid_history else retry + ':quota:1'
                        self.assertEqual(row, {'attempt': 1, 'workflow_id': key, 'receipt': None,
                                               'last_execution_error': 'agent_timeout'})
                        tickets = db.execute("""SELECT workflow_uuid,status,queue_name FROM dbos.workflow_status
                            WHERE workflow_uuid IN (%s,%s)""", (retry, retry + ':quota:1')).fetchall()
                        self.assertEqual(tickets, [{'workflow_uuid': key, 'status': 'DELAYED', 'queue_name': 'control'}])
                        self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts WHERE unit_id=%s',
                                                    (identifier,)).fetchone()['n'], int(paid_history))
        finally:
            with connect() as db:
                db.execute('DELETE FROM cooldowns WHERE key=%s', (cooldown,))

    def test_unpaid_quota_retry_waits_out_the_shared_cooldown_on_control(self):
        from rockingest_engine import account_health, workflows
        unit = self.unit('review_interpretation')
        identifier = str(unit['id'])
        ticket = f'retry:{identifier}:1'
        key = 'provider:' + self.account['id']
        config = copy.deepcopy(self.settings['configuration'])
        # This API account is commissioned but has no route for the task yet.
        api = {**self.account, 'id': uid(), 'provider': 'openai', 'access_type': 'api'}
        config['connections'].append(api)
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(config),))
            db.execute("""UPDATE units SET error_code='provider_rate_limited',attempt=1,workflow_id=%s WHERE id=%s""",
                       (ticket, identifier))
            db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,needs_vision,
                quality_first,route_offset,wait_code) VALUES(%s,0,0,'topo_verification',true,true,0,'provider_rate_limited')""",
                       (identifier,))
            db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '5 minutes','subscription_rate_limited')", (key,))

        def pending():
            with connect() as db:
                return db.execute('SELECT workflow_id,attempt,receipt FROM units WHERE id=%s', (identifier,)).fetchone()

        try:
            with patch.object(workflows, 'schedule_next') as schedule:
                with connect() as assembly, patch.object(workflows, 'VERSION_LOCK_STEP_SECONDS', 1), \
                        patch.object(workflows, 'VERSION_LOCK_PATIENCE_SECONDS', 1):
                    assembly.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (unit['version_id'],))
                    workflows.retry_once(identifier, 1)
                    self.assertEqual(pending(), {'workflow_id': ticket + ':quota:1', 'attempt': 1, 'receipt': None})
                    workflows.retry_once(identifier, 1)
                    workflows.retry_once(identifier, 1, 1)
                    workflows.retry_once(identifier, 1, 1)  # replay of the same timer
                self.assertEqual(pending()['workflow_id'], ticket + ':quota:2')
                schedule.assert_not_called()
                with connect() as db:
                    delayed = db.execute('''SELECT name,status,queue_name,priority,delay_until_epoch_ms-created_at AS delay
                        FROM dbos.workflow_status WHERE workflow_uuid=%s''', (ticket + ':quota:2',)).fetchone()
                    self.assertEqual((delayed['name'], delayed['status'], delayed['queue_name']), ('retry','DELAYED','control'))
                    self.assertGreater(delayed['priority'], 0, 'Source advancement must precede parked quota checks')
                    self.assertTrue(119000 <= delayed['delay'] <= 121000)
                    self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts WHERE unit_id=%s',
                                                (identifier,)).fetchone()['n'], 0)
                    # Assigning this same account as a fallback lets the next retry run.
                    config['routing']['tasks']['topo_verification']['fallbacks'].append(
                        {**self.choice, 'provider': api['provider'], 'accessType': api['access_type']})
                    # Use the real routing-change consumer. Its digest and delayed deadlines
                    # are isolated from the other tests that share this database.
                    from rockingest_engine import completion_policy
                    with db.transaction(force_rollback=True):
                        old = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
                        digest = completion_policy.routing_digest(db, old['configuration'])
                        db.execute('''INSERT INTO routing_epoch(id,digest) VALUES(1,%s)
                            ON CONFLICT(id) DO UPDATE SET digest=excluded.digest''', (digest,))
                        db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(config),))
                        completion_policy.reopen_on_routing_change(db)
                        due = db.execute('''SELECT q.status,q.delay_until_epoch_ms<=
                            (extract(epoch FROM clock_timestamp())*1000)::bigint AS due,
                            u.retry_at<=clock_timestamp() AS visible FROM units u JOIN dbos.workflow_status q
                            ON q.workflow_uuid=u.workflow_id WHERE u.id=%s''',(identifier,)).fetchone()
                        self.assertEqual(due, {'status': 'DELAYED', 'due': True, 'visible': True})
                    db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(config),))
                workflows.retry_once(identifier, 1, 1)
                schedule.assert_not_called()
                take_source_lock = workflows.lock_work_unit

                def check_lock_order(db, work_id):
                    with connect() as observer:
                        observer.execute('SELECT id FROM units WHERE id=%s FOR UPDATE NOWAIT', (work_id,))
                    return take_source_lock(db, work_id)

                with patch.object(workflows, 'lock_work_unit', side_effect=check_lock_order) as handoff:
                    workflows.retry_once(identifier, 1, 2)
                    handoff.assert_called_once()
                schedule.assert_called_once()
                self.assertEqual(pending(), {'workflow_id': None, 'attempt': 1, 'receipt': None})
                with connect() as db:
                    db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.settings['configuration']),))
                    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (ticket + ':quota:3', identifier))
                    self.assertIn(unit['id'], [r['id'] for r in account_health.release_quota_waits(db, self.account)])
                    db.execute("UPDATE provider_admissions SET state='cancelled' WHERE work_id=%s", (identifier,))
                    current = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
                    self.assertEqual(account_health.unpaid_quota_wait(db, current), 0)
        finally:
            with connect() as db:
                db.execute('DELETE FROM cooldowns WHERE key=%s', (key,))

    def test_long_quota_wait_observes_the_first_reset_and_wakes_the_exact_direct_task_on_restoration(self):
        from rockingest_engine import account_health
        from rockingest_engine.db import enqueue
        unit = self.unit('climb_topo_verify')
        identifier = str(unit['id'])
        base = f'retry:{identifier}:3:quota:'
        key = 'provider:' + self.account['id']
        with connect() as db, db.transaction(force_rollback=True):
            for check in (17, 18):
                enqueue(db, 'retry', base + str(check), [identifier, 3, check], delay=600, priority=1)
            current = db.execute("""UPDATE units SET attempt=3,error_code='provider_rate_limited',
                retry_at=now()+interval '10 minutes',workflow_id=%s WHERE id=%s RETURNING *""",
                (base + '18', identifier)).fetchone()
            db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,
                needs_vision,quality_first,route_offset,wait_code) VALUES(%s,0,2,'topo_verification',
                true,true,0,'provider_rate_limited')""", (identifier,))
            db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '2 days','subscription_rate_limited')", (key,))
            self.assertEqual([account_health.unpaid_quota_wait(db, current, quota_check=n) for n in (0,1,2,3,4,1900)],
                             [60,120,240,480,600,600])
            db.execute("UPDATE cooldowns SET until_at=now()+interval '23 seconds' WHERE key=%s", (key,))
            self.assertEqual(account_health.unpaid_quota_wait(db, current, quota_check=18), 23)

            def ready():
                return [r['workflow_uuid'] for r in db.execute("""SELECT workflow_uuid FROM dbos.workflow_status
                    WHERE workflow_uuid=ANY(%s) AND delay_until_epoch_ms<=(extract(epoch FROM clock_timestamp())*1000)::bigint""",
                    ([base+'17',base+'18'],)).fetchall()]

            account_health.wake_parked_quota_checks(db, ['parser_repair'])
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            account_health.wake_parked_quota_checks(db)
            self.assertEqual(ready(), [])
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('DELETE FROM cooldowns WHERE key=%s', (key,))
            account_health.release_quota_waits(db, self.account)
            self.assertEqual(ready(), [base+'18'])
            row = db.execute("""SELECT workflow_id,receipt,attempt,retry_at<=clock_timestamp() AS due
                FROM units WHERE id=%s""", (identifier,)).fetchone()
            self.assertEqual(row, {'workflow_id': base+'18', 'receipt': None, 'attempt': 3, 'due': True})

    def session(self,stack):
        db=stack.enter_context(connect());db.autocommit=True
        return db

    def worker(self, unit, status='PENDING', heartbeat='now()'):
        from rockingest_engine.db import enqueue
        key='unit:'+str(unit['id'])+':0'
        with connect() as db:
            enqueue(db,'unit',key,[str(unit['id']),0],queue='inference')
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,unit['id']))
            db.execute('UPDATE dbos.workflow_status SET status=%s WHERE workflow_uuid=%s',(status,key))
            if status=='PENDING':
                db.execute('''INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,heartbeat_at)
                    VALUES(%s,%s,%s,0,'verification','''+heartbeat+')',
                    (uid(),unit['id'],unit['version_id']))

    def test_hintless_429s_from_separate_work_route_to_the_allowed_alternate(self):
        from climbing_ingest_worker.agent_runtime import AgentError, subscription_failure

        claude_home = self.directory / 'claude'
        claude_home.mkdir()
        claude = {**self.account, 'id': uid(), 'provider': 'anthropic',
                  'credential_file': str(claude_home / 'credentials.json')}
        primary = {**self.choice, 'provider': 'anthropic'}
        task = 'topo_verification'
        configuration = self.settings['configuration']
        unconfigured_paid = {**claude, 'id': uid(), 'access_type': 'api'}
        configuration['connections'].extend([claude, unconfigured_paid])
        policy = configuration['routing']['tasks'][task]
        policy.update(primary=primary, fallbacks=[self.choice])
        fixtures.save_settings(self, self.settings)
        attempts = []

        explicit = None
        concurrent_reset = False

        def response(connection, *_args):
            attempts.append(connection['id'])
            if connection['id'] == claude['id']:
                if explicit:
                    raise explicit
                if concurrent_reset:
                    with connect() as db:
                        db.execute("""UPDATE cooldowns SET until_at=now()+interval '20 minutes',
                            reason='subscription_rate_limited' WHERE key=%s""", ('provider:'+claude['id'],))
                raise AgentError('subscription_rate_limited', retryable=True)
            return '{"ok":true}', {}

        def attempt(unit, number):
            return provider.invoke(task, 'synthetic ' + str(unit['id']), {}, str(unit['id']), number,
                                   self.settings, quality_first=True)

        def cooldown():
            with connect() as db:
                return db.execute("""SELECT reason, floor(extract(epoch FROM until_at-now()))::integer AS seconds
                    FROM cooldowns WHERE key=%s""", ('provider:'+claude['id'],)).fetchone()

        def expire_probe():
            with connect() as db:
                db.execute("UPDATE cooldowns SET until_at=now()-interval '1 second' WHERE key=%s",
                           ('provider:'+claude['id'],))

        with patch.object(provider, 'subscription', side_effect=response), \
             patch.object(provider, 'native_api', side_effect=AssertionError('unconfigured paid fallback')), \
             patch.object(provider, 'prepare_call_directory', return_value=((), 'fixture')):
            first, second = self.unit(), self.unit()
            for unit, expected in ((first, 60), (second, 600)):
                with self.assertRaisesRegex(AgentError, 'subscription_rate_limited') as refusal:
                    attempt(unit, 0)
                self.assertEqual(refusal.exception.retry_after, 1)
                self.assertIn(cooldown()['seconds'], range(expected - 2, expected + 1))
                if unit is first:
                    expire_probe()
            self.assertTrue(attempt(second, 1)['output']['ok'])
            self.assertEqual(attempts, [claude['id'], claude['id'], self.account['id']])

            # A next eligible option may not spend on an unconfigured route.
            # Once the approved alternate has its own hard-limit cooldown,
            # keep the Claude baseline delay rather than pacing the only route.
            expire_probe()
            with connect() as db:
                db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '1 hour','subscription_rate_limited')",
                           ('provider:'+self.account['id'],))
            with self.assertRaisesRegex(AgentError, 'subscription_rate_limited') as refusal:
                attempt(self.unit(), 0)
            self.assertIn(refusal.exception.retry_after, range(58, 61))
            self.assertIn(cooldown()['seconds'], range(58, 61))
            self.assertEqual(attempts[-1], claude['id'])

            expire_probe()
            explicit = subscription_failure('{"message":"rate limit","headers":{"Retry-After":"1200"}}', '')
            with self.assertRaisesRegex(AgentError, 'subscription_rate_limited'):
                attempt(self.unit(), 0)
            self.assertIn(cooldown()['seconds'], range(1198, 1202))
            self.assertEqual(cooldown()['reason'], 'subscription_rate_limited')

            # Simulate explicit reset evidence landing after provider selection
            # and before a late hintless error is persisted.
            expire_probe()
            explicit = None
            concurrent_reset = True
            with self.assertRaisesRegex(AgentError, 'subscription_rate_limited'):
                attempt(self.unit(), 0)
            self.assertIn(cooldown()['seconds'], range(1198, 1201))
            self.assertEqual(cooldown()['reason'], 'subscription_rate_limited')



    def test_learning_budget_is_configured_and_paid_results_survive_budget_changes(self):
        self.settings['interpretation_limits']={'callSeconds':1700,'outputTokens':24000}
        for kind in ('parser_repair','parser_observe','parser_verify_observation'):
            with self.subTest(kind=kind):
                unit=self.unit(kind)
                with patch.object(provider,'subscription',return_value=('{"ok":true}',{})) as native, \
                     patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
                    result=provider.invoke('parser_repair','budget '+kind,{},str(unit['id']),0,self.settings)
                    request=native.call_args.args[2]
                    self.assertEqual((request.timeout_seconds,request.max_output_tokens),(1700,24000))
                with connect() as db:
                    row=db.execute('SELECT selection FROM agent_attempts WHERE unit_id=%s',(unit['id'],)).fetchone()
                    self.assertEqual(row['selection']['execution'],self.settings['interpretation_limits'])
                    # An older paid response has no execution metadata at all.
                    db.execute("UPDATE agent_attempts SET selection=selection-'execution' WHERE unit_id=%s",(unit['id'],))
                updated={**self.settings,'interpretation_limits':{'callSeconds':30,'outputTokens':1024}}
                with patch.object(provider,'subscription') as native:
                    self.assertEqual(provider.invoke('parser_repair','budget '+kind,{},str(unit['id']),0,updated),result)
                    native.assert_not_called()

    def test_a_slow_provider_gets_the_interpretation_budget_on_every_call(self):
        # Grok answers slowly: a fixed 240 s cut off every image-heavy topo check it was given (2026-11-19).
        for limits,expected in ((None,(1200,32768)),({'callSeconds':1500,'outputTokens':20000},(1500,20000))):
            with self.subTest(limits=limits):
                settings={**self.settings,**({'interpretation_limits':limits} if limits else {})}
                unit=self.unit()
                with patch.object(provider,'subscription',return_value=('{"ok":true}',{})) as native, \
                     patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
                    provider.invoke('topo_verification','slow provider '+str(limits),{},str(unit['id']),0,settings)
                    request=native.call_args.args[2]
                    self.assertEqual((request.timeout_seconds,request.max_output_tokens),expected)

    def test_interrupted_legacy_learning_attempt_preserves_its_original_budget(self):
        unit=self.unit('parser_observe')
        with patch.object(provider,'subscription',side_effect=SystemExit), \
             patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
            with self.assertRaises(SystemExit):
                provider.invoke('parser_repair','interrupted',{},str(unit['id']),0,self.settings)
        with connect() as db:
            db.execute("UPDATE agent_attempts SET selection=selection-'execution' WHERE unit_id=%s",(unit['id'],))
        self.settings['interpretation_limits']={'callSeconds':1800,'outputTokens':32768}
        with patch.object(provider,'subscription',return_value=('{"ok":true}',{})) as native, \
             patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
            provider.invoke('parser_repair','interrupted',{},str(unit['id']),0,self.settings)
            request=native.call_args.args[2]
            self.assertEqual((request.timeout_seconds,request.max_output_tokens),(240,12000))

    def test_concurrent_source_and_parser_calls_wait_without_attempt_or_cooldown(self):
        first,second=self.unit(),self.unit('parser_observe')
        started,finish=Event(),Event()
        def native(*args):
            started.set();self.assertTrue(finish.wait(10));return '{"ok":true}',{}
        with patch.object(provider,'subscription',side_effect=native), patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
            with ThreadPoolExecutor(max_workers=2) as pool:
                running=pool.submit(provider.invoke,'topo_extraction','first',{},str(first['id']),0,self.settings)
                self.assertTrue(started.wait(10))
                try:
                    with self.assertRaisesRegex(admission.Waiting,admission.WAIT):
                        provider.invoke('parser_repair','second',{},str(second['id']),0,self.settings)
                    with connect() as db:
                        self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts WHERE unit_id=%s',(second['id'],)).fetchone()['n'],0)
                        self.assertIsNone(db.execute('SELECT 1 FROM cooldowns WHERE key=%s',('provider:'+self.account['id'],)).fetchone())
                finally:finish.set()
                self.assertTrue(running.result(timeout=10)['output']['ok'])
            result=provider.invoke('parser_repair','second',{},str(second['id']),0,self.settings)
            self.assertTrue(result['output']['ok'])

    def test_oldest_parser_waiter_keeps_turn_across_retry_and_new_source_arrival(self):
        first,parser,new=self.unit(),self.unit('parser_observe'),self.unit()
        with ExitStack() as stack:
            a,b,c=[self.session(stack) for _ in range(3)]
            running=admission.reserve(a,'topo_extraction',str(first['id']),0,self.settings)
            running.__enter__()
            try:
                with self.assertRaises(admission.Waiting):
                    with admission.reserve(b,'parser_repair',str(parser['id']),0,self.settings):pass
                with connect() as db:
                    original=db.execute('SELECT requested_at FROM provider_admissions WHERE work_id=%s',(parser['id'],)).fetchone()['requested_at']
                    db.execute('UPDATE units SET attempt=1 WHERE id=%s',(parser['id'],))
                self.worker(parser)
                with connect() as db:db.execute('UPDATE execution_spans SET attempt=1 WHERE unit_id=%s',(parser['id'],))
            finally:running.__exit__(None,None,None)
            with self.assertRaises(admission.Waiting):
                with admission.reserve(c,'topo_extraction',str(new['id']),0,self.settings):pass
            with admission.reserve(b,'parser_repair',str(parser['id']),1,self.settings):
                with connect() as db:self.assertEqual(db.execute('SELECT requested_at FROM provider_admissions WHERE work_id=%s',(parser['id'],)).fetchone()['requested_at'],original)
            with admission.reserve(c,'topo_extraction',str(new['id']),0,self.settings):pass

    def test_shared_two_call_limit_and_distinct_accounts(self):
        second=copy.deepcopy(self.account);second['id']=uid()
        (self.directory/'second').mkdir();second['credential_file']=str(self.directory/'second'/'credentials.json')
        self.settings['configuration']['connections'].append(second)
        third=copy.deepcopy(second);third['id']=uid()
        (self.directory/'third').mkdir();third['credential_file']=str(self.directory/'third'/'credentials.json')
        self.settings['configuration']['connections'].append(third)
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.settings['configuration']),))
        units=[self.unit() for _ in range(3)]
        with ExitStack() as stack:
            sessions=[self.session(stack) for _ in units]
            selected=[]
            for db,unit in zip(sessions[:2],units[:2]):
                selected.append(stack.enter_context(admission.reserve(db,'topo_extraction',str(unit['id']),0,self.settings))[0]['id'])
            self.assertEqual(set(selected),{self.account['id'],second['id']})
            with self.assertRaises(admission.Waiting):
                with admission.reserve(sessions[2],'topo_extraction',str(units[2]['id']),0,self.settings):pass

    def test_worker_loss_releases_lease_and_preserves_the_recovered_request(self):
        old,new=self.unit(),self.unit()
        with connect() as db:
            db.execute("INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,needs_vision,quality_first,route_offset,state,exclusive_key) VALUES(%s,0,0,'topo_extraction',false,false,0,'running',%s)",
                       (old['id'],admission.exclusive_key(self.account)))
        with ExitStack() as stack:
            a,b=self.session(stack),self.session(stack)
            with admission.reserve(b,'topo_extraction',str(new['id']),0,self.settings):pass
            with admission.reserve(a,'topo_extraction',str(old['id']),0,self.settings):pass
            with admission.reserve(b,'topo_extraction',str(new['id']),0,self.settings):pass

    def waiting_without_worker(self, status=None, heartbeat='now()'):
        old,selected=self.unit(),self.unit()
        with credential_lock(self.account['credential_file'],'subscription'):
            with ExitStack() as stack:
                db=self.session(stack)
                with self.assertRaises(admission.Waiting):
                    with admission.reserve(db,'topo_extraction',str(old['id']),0,self.settings):pass
        if status:self.worker(old,status,heartbeat)
        with connect() as db:
            before=db.execute('SELECT * FROM provider_admissions WHERE work_id=%s',(old['id'],)).fetchone()
        with ExitStack() as stack:
            db=self.session(stack)
            try:
                with admission.reserve(db,'topo_extraction',str(selected['id']),0,self.settings):pass
            except admission.Waiting:
                self.fail('A waiter with no executing worker reserved an idle native slot')
        with connect() as db:
            after=db.execute('SELECT * FROM provider_admissions WHERE work_id=%s',(old['id'],)).fetchone()
            self.assertEqual(after['requested_at'],before['requested_at'])
            self.assertEqual(after['state'],'waiting')
            self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts WHERE unit_id=ANY(%s::uuid[])',
                                       ([old['id'],selected['id']],)).fetchone()['n'],0)

    def test_recently_retried_work_returned_to_scheduler_cannot_reserve_a_slot(self):
        self.waiting_without_worker()

    def test_enqueued_work_cannot_reserve_a_slot_before_its_worker_starts(self):
        self.waiting_without_worker('ENQUEUED')

    def test_stale_pending_work_cannot_reserve_a_slot_after_worker_loss(self):
        self.waiting_without_worker('PENDING',"now()-interval '30 seconds'")

    def test_paid_response_replay_does_not_wait_for_busy_account(self):
        unit=self.unit()
        with patch.object(provider,'subscription',return_value=('{"ok":true}',{})) as native, \
             patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
            provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
            with credential_lock(self.account['credential_file'],'subscription'):
                result=provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
            self.assertTrue(result['output']['ok']);self.assertEqual(native.call_count,1)

    def test_external_credential_lease_waits_before_attempt_and_nested_execution_reuses_lease(self):
        unit=self.unit()
        with credential_lock(self.account['credential_file'],'subscription'):
            with patch.object(provider,'subscription') as native:
                with self.assertRaises(admission.Waiting):
                    provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
                native.assert_not_called()
        with ExitStack() as stack:
            db=self.session(stack)
            with admission.reserve(db,'topo_extraction',str(unit['id']),0,self.settings):
                with subscription_slot(self.account,timeout=0):pass
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts WHERE unit_id=%s',(unit['id'],)).fetchone()['n'],0)

    def test_abandoned_reservation_and_retired_waiter_do_not_block_other_sources(self):
        old,new=self.unit(),self.unit()
        with connect() as db:
            db.execute("INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,needs_vision,quality_first,route_offset,state,exclusive_key) VALUES(%s,0,0,'topo_extraction',false,false,0,'running',%s)",
                       (old['id'],admission.exclusive_key(self.account)))
            db.execute('UPDATE sources SET retired_at=now() WHERE id=(SELECT source_id FROM versions WHERE id=%s)',(old['version_id'],))
        with ExitStack() as stack:
            db=self.session(stack)
            with admission.reserve(db,'topo_extraction',str(new['id']),0,self.settings):pass
        with connect() as db:self.assertEqual(db.execute('SELECT state FROM provider_admissions WHERE work_id=%s',(old['id'],)).fetchone()['state'],'cancelled')

    def subscription_and_api(self):
        api={**self.account,'id':uid(),'provider':'openai','access_type':'api'}
        config={'connections':[self.account,api],'routing':{'tasks':{'topo_extraction':{
            'primary':{'provider':'openai','accessType':'api','model':'fixture','reasoningSettings':{}},
            'fallbacks':[self.choice]}}}}
        return api,config

    def request(self,**values):
        return {'work_id':uid(),'task':'topo_extraction','attempt':0,'route_offset':0,'quality_first':False,'needs_vision':False,**values}

    def test_subscription_goes_first_even_when_api_was_set_ahead_and_on_retries(self):
        api,config=self.subscription_and_api()
        for values in ({},{'attempt':1},{'route_offset':1},{'quality_first':True}):
            self.assertEqual([account['id'] for account,_ in admission.options(config,self.request(**values),[])],
                             [self.account['id']],values)

    def test_pinned_api_experiment_cannot_bypass_a_usable_subscription(self):
        api,config=self.subscription_and_api()
        request=self.request(pinned={'connection':api,'choice':config['routing']['tasks']['topo_extraction']['primary']})
        self.assertEqual(admission.options(config,request,[]),[])

    def test_other_ready_source_gets_capacity_before_second_call_from_same_source(self):
        config=self.settings['configuration']
        first=self.request(version_id='first');second=self.request(version_id='second')
        planned=admission.plan([first,second],config,[],slots=1,active_versions=['first'])
        self.assertEqual(list(planned),[str(second['work_id'])])

    def test_transport_circuit_allows_one_probe_and_recovers_after_lease_loss(self):
        from rockingest_engine import provider_circuits as circuit
        first,second=uid(),uid()
        with connect() as db,db.transaction(force_rollback=True):
            circuit.failed(db,self.account,'agent_provider_unavailable')
            self.assertFalse(circuit.claim(db,self.account,first))
            db.execute('UPDATE provider_circuits SET next_probe_at=now() WHERE connection_id=%s',(self.account['id'],))
            self.assertTrue(circuit.claim(db,self.account,first))
            db.execute("""INSERT INTO provider_admissions(work_id,attempt,task,needs_vision,quality_first,route_offset,state)
                VALUES(%s,0,'topo_extraction',false,false,0,'running')""",(first,))
            self.assertFalse(circuit.claim(db,self.account,second))
            db.execute("UPDATE provider_admissions SET state='finished' WHERE work_id=%s",(first,))
            self.assertTrue(circuit.claim(db,self.account,second))
            circuit.succeeded(db,self.account['id'])
            self.assertFalse(db.execute('SELECT 1 FROM provider_circuits WHERE connection_id=%s',(self.account['id'],)).fetchone())

    def test_api_takes_work_only_when_no_subscription_is_usable(self):
        api,config=self.subscription_and_api()
        request=self.request()
        busy=admission.exclusive_key(self.account)
        self.assertEqual(admission.plan([request],config,[],occupied=[busy]),{},'a busy subscription is waited for')
        limited=[{'key':'provider:'+self.account['id'],'seconds':60,'reason':'agent_rate_limited'}]
        self.assertEqual(admission.plan([request],config,limited)[str(request['work_id'])][0]['id'],api['id'])

    def test_busy_healthy_fallback_is_not_reported_as_authentication_failure(self):
        claude={**self.account,'id':uid(),'provider':'anthropic'}
        config=self.settings['configuration'];config['connections'].append(claude)
        choice={**self.choice,'provider':'anthropic'}
        config['routing']['tasks']['topo_extraction']={'primary':choice,'fallbacks':[self.choice]}
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
            connection_health.failed(db,claude,'agent_auth_revoked')
        first,second=self.unit(),self.unit()
        with ExitStack() as stack:
            a,b=self.session(stack),self.session(stack)
            with admission.reserve(a,'topo_extraction',str(first['id']),0,self.settings):
                with self.assertRaisesRegex(admission.Waiting,admission.WAIT):
                    with admission.reserve(b,'topo_extraction',str(second['id']),0,self.settings):pass

    def test_model_rejection_rests_that_route_and_the_next_route_takes_the_work(self):
        # Production 2026-11-01: OpenAI rejected gpt-6.1-sol for the subscription;
        # admission kept choosing it and never offered the Claude or Grok fallbacks.
        class Rejected(Exception):
            error_code='agent_model_unavailable'
        fallback={**self.account,'id':uid(),'provider':'anthropic'}
        choice={**self.choice,'provider':'anthropic','model':'fallback'}
        config=self.settings['configuration'];config['connections'].append(fallback)
        config['routing']['tasks']['parser_repair']={'primary':self.choice,'fallbacks':[choice]}
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
            db.execute("DELETE FROM cooldowns WHERE key LIKE 'route:%%'")
        self.addCleanup(lambda: connect().__enter__().execute("DELETE FROM cooldowns WHERE key LIKE 'route:%%'"))
        unit=self.unit('parser_observe')
        with patch.object(provider,'subscription',side_effect=Rejected()), \
             patch.object(provider,'prepare_call_directory',return_value=((), 'fixture')):
            with self.assertRaises(Rejected) as raised:
                provider.invoke('parser_repair','rejected',{},str(unit['id']),0,self.settings)
        self.assertEqual(raised.exception.retry_after,5)
        with connect() as db:
            self.assertTrue(db.execute('SELECT 1 FROM cooldowns WHERE key=%s AND until_at>now()',
                                       (admission.route_key(self.account,self.choice),)).fetchone())
            self.assertTrue(admission.remaining_routes(db,str(unit['id'])))
        with ExitStack() as stack:
            with admission.reserve(self.session(stack),'parser_repair',str(unit['id']),1,self.settings) as (account,chosen,_):
                self.assertEqual((account['id'],chosen['model']),(fallback['id'],'fallback'))
        with connect() as db:
            admission.reject_route(db,fallback,choice,'agent_model_unavailable')
            self.assertFalse(admission.remaining_routes(db,str(unit['id'])))
        with ExitStack() as stack:
            with self.assertRaisesRegex(admission.Waiting,'provider_routes_unavailable'):
                with admission.reserve(self.session(stack),'parser_repair',str(unit['id']),2,self.settings):pass
        with connect() as db:
            # Real work found no route: recorded for the "no suitable AI agent" notice.
            self.assertTrue(db.execute("SELECT 1 FROM route_gaps WHERE task='parser_repair'").fetchone())

    def test_a_route_waiting_only_for_a_rate_limit_still_counts_as_remaining(self):
        fallback={**self.account,'id':uid(),'provider':'anthropic'}
        choice={**self.choice,'provider':'anthropic'}
        config=self.settings['configuration'];config['connections'].append(fallback)
        config['routing']['tasks']['parser_repair']={'primary':self.choice,'fallbacks':[choice]}
        unit=self.unit('parser_observe')
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
            db.execute("""INSERT INTO provider_admissions(work_id,attempt,task,needs_vision,quality_first,route_offset)
                VALUES(%s,0,'parser_repair',false,false,0)""",(unit['id'],))
            admission.reject_route(db,self.account,self.choice,'agent_model_unavailable')
            db.execute("""INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+interval '10 minutes','subscription_rate_limited')
                ON CONFLICT(key) DO UPDATE SET until_at=excluded.until_at,reason=excluded.reason""",('provider:'+fallback['id'],))
            self.assertTrue(admission.remaining_routes(db,str(unit['id'])))
            connection_health.failed(db,fallback,'agent_auth_revoked')
            self.assertFalse(admission.remaining_routes(db,str(unit['id'])))
            db.execute("DELETE FROM cooldowns WHERE key LIKE 'route:%%' OR key=%s",('provider:'+fallback['id'],))

    def test_openai_calls_serialize_only_while_token_renewal_is_due(self):
        import base64,json,time
        from climbing_ingest_worker import agent_runtime
        def credential(expires_in):
            payload=base64.urlsafe_b64encode(json.dumps({'exp':time.time()+expires_in}).encode()).decode().rstrip('=')
            path=self.directory/('auth-%d.json'%expires_in)
            path.write_text(json.dumps({'tokens':{'access_token':'h.'+payload+'.s'}}))
            return str(path)
        fresh,due=credential(86400),credential(60)
        self.assertFalse(agent_runtime.openai_renewal_due(fresh))
        self.assertTrue(agent_runtime.openai_renewal_due(due))
        self.assertFalse(agent_runtime.openai_renewal_due(str(self.directory/'missing.json')))
        (self.directory/'garbled.json').write_text('{')
        self.assertTrue(agent_runtime.openai_renewal_due(str(self.directory/'garbled.json')))
        with agent_runtime.openai_renewal_lease(fresh), agent_runtime.openai_renewal_lease(fresh):pass
        with agent_runtime.openai_renewal_lease(due):
            with self.assertRaisesRegex(agent_runtime.AgentError,'agent_credential_busy'):
                with agent_runtime.credential_lock(due,'subscription',timeout=0.1):pass

    def test_grok_calls_share_a_sign_in_except_while_it_may_renew(self):
        import json,time
        from climbing_ingest_worker import agent_runtime
        def credential(seconds, entries=1):
            stamp=time.strftime('%Y-%m-%dT%H:%M:%S',time.gmtime(time.time()+seconds))+'.256532287Z'
            Path(self.account['credential_file']).write_text(json.dumps({f'https://auth.x.ai::fixture{i}':
                {'expires_at':stamp,'key':'synthetic','refresh_token':'synthetic'} for i in range(entries)}))
        credential(6*3600)
        self.assertTrue(agent_runtime.parallel_subscription(self.account))
        self.assertIsNone(admission.exclusive_key(self.account))
        units=[self.unit() for _ in range(2)]
        with ExitStack() as stack:
            for unit in units:
                account=stack.enter_context(admission.reserve(self.session(stack),'topo_extraction',str(unit['id']),0,self.settings))[0]
                self.assertEqual(account['id'],self.account['id'],'two calls share one fresh Grok sign-in')
        for seconds,entries in ((600,1),(6*3600,2)):
            credential(seconds,entries)
            self.assertFalse(agent_runtime.parallel_subscription(self.account))
            self.assertIsNotNone(admission.exclusive_key(self.account))
            with subscription_slot(self.account,timeout=0):
                with self.assertRaisesRegex(agent_runtime.AgentError,'agent_credential_busy'):
                    with agent_runtime.credential_lock(self.account['credential_file'],'subscription',timeout=0.1):pass
        Path(self.account['credential_file']).write_text('{')
        self.assertFalse(agent_runtime.parallel_subscription(self.account),'an unreadable sign-in serializes')
        Path(self.account['credential_file']).unlink()

    def test_waiting_span_is_not_failed_execution_or_active_processing_time(self):
        from datetime import datetime,timezone
        unit=self.unit()
        with self.assertRaises(admission.Waiting):
            with timing.execution(unit):raise admission.Waiting()
        with connect() as db:
            spans=db.execute('SELECT * FROM execution_spans WHERE unit_id=%s',(unit['id'],)).fetchall()
        self.assertEqual(spans[0]['outcome'],'waiting')
        self.assertEqual(timing.active_seconds(spans,datetime.now(timezone.utc)),0)

    def test_later_account_hold_and_administrative_pause_are_checked_before_native_start(self):
        unit=self.unit()
        with connect() as db:db.execute('UPDATE settings SET revision=2 WHERE id=1')
        with patch.object(provider,'subscription') as native:
            with self.assertRaisesRegex(admission.Waiting,'inference_settings_changed'):
                provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
            with connect() as db:db.execute('UPDATE settings SET paused=true WHERE id=1')
            with self.assertRaisesRegex(admission.Waiting,'administrative_pause'):
                provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
            native.assert_not_called()

    def test_paused_source_queue_does_not_prevent_an_explicit_account_check(self):
        unit=self.unit()
        with credential_lock(self.account['credential_file'],'subscription'):
            with self.assertRaises(admission.Waiting):
                provider.invoke('topo_extraction','fixture',{},str(unit['id']),0,self.settings)
        with connect() as db:db.execute('UPDATE settings SET paused=true WHERE id=1')
        with ExitStack() as stack:
            db=self.session(stack)
            with admission.reserve(db,'topo_verification',uid(),0,self.settings):pass


class RejectionRestTests(unittest.TestCase):
    """A single transient "model unavailable" must not rest the only route for 6 h (2026-11-19)."""

    def rest(self, history, code='agent_model_unavailable'):
        class Db:
            def execute(self, sql, params):
                class Rows:
                    def fetchall(self):
                        return [{'state': s, 'error_code': e} for s, e in history]
                return Rows()
        return admission.rejection_seconds(Db(), {'id': 'a'}, {'model': 'grok'}, code)

    def test_a_first_transient_rejection_rests_briefly_and_doubles_while_it_repeats(self):
        unavailable = ('failed', 'agent_model_unavailable')
        self.assertEqual(self.rest([]), admission.FIRST_REJECTION_SECONDS)
        self.assertEqual(self.rest([unavailable]), admission.FIRST_REJECTION_SECONDS)
        self.assertEqual(self.rest([unavailable, unavailable]), 2 * admission.FIRST_REJECTION_SECONDS)
        self.assertEqual(self.rest([unavailable] * 3), min(3600, 4 * admission.FIRST_REJECTION_SECONDS))
        self.assertEqual(self.rest([unavailable] * admission.REJECTIONS_BEFORE_REST), admission.MODEL_REJECTION_SECONDS)

    def test_a_success_resets_the_count(self):
        unavailable = ('failed', 'agent_model_unavailable')
        self.assertEqual(self.rest([unavailable, ('succeeded', None), unavailable, unavailable]),
                         admission.FIRST_REJECTION_SECONDS)

    def test_a_rejected_setting_still_rests_fully(self):
        self.assertEqual(self.rest([], 'agent_reasoning_effort_invalid'), admission.MODEL_REJECTION_SECONDS)
