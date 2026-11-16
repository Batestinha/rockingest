"""Authentication recovery cannot spend semantic budgets or waive newer failures."""
import copy
import hashlib
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import account_health, connection_health as health, provider
from rockingest_engine.db import connect, uid
import test_engine as fixtures


class ConnectionHealthTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def configuration(self):
        account = {'id':uid(),'enabled':True,'provider':'openai','access_type':'api',
                   'credential_file':'/private/fixture','capabilities':{}}
        choice = {'provider':'openai','accessType':'api','model':'fixture','reasoningSettings':{}}
        config = {'connections':[account], 'routing':{'tasks':{
            'topo_verification':{'primary':choice,'fallbacks':[]}}}}
        with connect() as db:
            db.execute('''INSERT INTO settings(id,configuration) VALUES(1,%s)
                ON CONFLICT(id) DO UPDATE SET configuration=excluded.configuration''',(Jsonb(config),))
        return account,config

    def test_expired_authentication_cooldown_never_admits_an_ordinary_call(self):
        account,_ = self.configuration()
        for code in health.AUTH_ERRORS:
            self.assertEqual(account_health.available_accounts([account],[],[
                {'key':'provider:'+account['id'],'seconds':0,'reason':code}]),[])

    def test_equal_primaries_survive_auth_and_quota_failure_before_using_fallback(self):
        accounts=[{'id':uid(),'enabled':True,'provider':name,'access_type':'api',
                   'credential_file':'/private/fixture','capabilities':{'testedModels':['fixture-'+name]}}
                  for name in ('openai','anthropic','xai')]
        choices=[{'provider':a['provider'],'accessType':'api','model':'fixture-'+a['provider'],
                  'reasoningSettings':{}} for a in accounts]
        config={'connections':accounts,'routing':{'tasks':{'topo_verification':{
            'primary':choices[0],'fallbacks':choices[1:],'primaryCount':2}}}}
        settings={'revision':1,'configuration':config}
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
        from climbing_ingest_worker.task_routing import ordered_choices
        keys={}
        while len(keys)<2:
            key=uid();keys.setdefault(ordered_choices(config['routing']['tasks']['topo_verification'],key)[0]['provider'],key)
        with patch.object(provider,'native_api',return_value=('{"ok":true}',{})) as native:
            for name,job in keys.items():
                self.assertEqual(provider.invoke('topo_verification',job,{},job,0,settings)['provider']['provider'],name)
            with connect() as db:health.failed(db,accounts[1],'agent_auth_revoked')
            job=uid()
            self.assertEqual(provider.invoke('topo_verification',job,{},job,7,settings)['provider']['provider'],'openai')
            with connect() as db:
                db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '1 hour','subscription_rate_limited')",
                           ('provider:'+accounts[0]['id'],))
            job=uid()
            self.assertEqual(provider.invoke('topo_verification',job,{},job,8,settings)['provider']['provider'],'xai')
            self.assertEqual(native.call_count,4)

    def test_equal_primaries_take_a_route_offset_but_not_an_attempt(self):
        # With equal primaries a work item always started on its own primary.
        from rockingest_engine import provider_admission as admission
        from climbing_ingest_worker.task_routing import ordered_choices
        names=('openai','anthropic','xai')
        accounts=[{'id':uid(),'enabled':True,'provider':name,'access_type':'subscription',
                   'credential_file':'/private/fixture-'+name,'capabilities':{'testedModels':['fixture']}} for name in names]
        choices=[{'provider':name,'accessType':'subscription','model':'fixture','reasoningSettings':{}} for name in names]
        policy={'primary':choices[0],'fallbacks':choices[1:],'primaryCount':2}
        config={'connections':accounts,'routing':{'tasks':{'topo_verification':policy}}}
        request={'work_id':uid(),'task':'topo_verification','attempt':0,'route_offset':0,'quality_first':False,'needs_vision':False}
        own=[choice['provider'] for choice in ordered_choices(policy,request['work_id'])]
        order=lambda **values:[account['provider'] for account,_ in admission.options(config,{**request,**values},[])]
        self.assertEqual(order(),own)
        self.assertEqual(order(attempt=3),own,'equal primaries are shared out by work item, not by attempt')
        self.assertEqual(order(route_offset=1),own[1:]+own[:1])
        self.assertEqual(order(route_offset=1,quality_first=True),own)

    def test_a_route_that_left_the_work_unanswered_is_not_retried_first(self):
        # Cabo da Roca 2026-11-15: an OpenAI timeout left an ink-region part only an
        # incomplete reply; every retry started on the same route and replayed it.
        accounts=[{'id':uid(),'enabled':True,'provider':name,'access_type':'api',
                   'credential_file':'/private/fixture','capabilities':{'testedModels':['fixture-'+name]}}
                  for name in ('openai','anthropic','xai')]
        choices=[{'provider':a['provider'],'accessType':'api','model':'fixture-'+a['provider'],
                  'reasoningSettings':{}} for a in accounts]
        policy={'primary':choices[0],'fallbacks':choices[1:],'primaryCount':2}
        config={'connections':accounts,'routing':{'tasks':{'topo_verification':policy}}}
        settings={'revision':1,'configuration':config}
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
        from climbing_ingest_worker.task_routing import ordered_choices
        job=uid();own=[choice['provider'] for choice in ordered_choices(policy,job)]
        with patch.object(provider,'native_api',return_value=('{"ok":true}',{})) as native:
            self.assertEqual(provider.invoke('topo_verification','fixture',{},job,0,settings)['provider']['provider'],own[0])
            with connect() as db:
                # The call ran out of time: its reply is retained as incomplete evidence.
                db.execute("UPDATE agent_attempts SET state='partial',output_blob=NULL,error_code='agent_timeout' WHERE unit_id=%s",(job,))
                self.assertEqual(provider.retry_route_offset(db,'topo_verification',job,settings),1)
            retry=provider.invoke('topo_verification','fixture',{},job,1,settings)
        self.assertEqual(retry['provider']['provider'],own[1])
        self.assertEqual(native.call_count,2,'a real call on the next route, not the retained reply')
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM agent_attempts WHERE unit_id=%s AND attempt=0',(job,)).fetchone()['state'],
                             'partial','the incomplete reply stays as evidence')
            self.assertEqual(provider.retry_route_offset(db,'runtime_review',job,settings),0,'a task without equal primaries')
        # An unparsable reply is replayed the same way; the next call moves on too.
        job=uid();own=[choice['provider'] for choice in ordered_choices(policy,job)]
        with patch.object(provider,'native_api',return_value=('not json',{})):
            with self.assertRaisesRegex(RuntimeError,'provider_output_invalid_json'):
                provider.invoke('topo_verification','unparsable',{},job,0,settings)
        with patch.object(provider,'native_api',return_value=('{"ok":true}',{})) as native:
            retry=provider.invoke('topo_verification','unparsable',{},job,1,settings)
        self.assertEqual((retry['provider']['provider'],native.call_count),(own[1],1))

    def test_credential_replacement_and_later_failure_fence_old_results(self):
        account,config = self.configuration(); old=copy.deepcopy(account)
        with connect() as db:
            self.assertTrue(health.failed(db,account,'agent_auth_revoked'))
            first=health.snapshot(db,account)
            self.assertFalse(health.admits(db,account))
            self.assertTrue(health.admits(db,account,first))
            health.failed(db,account,'agent_auth_revoked')
            self.assertFalse(health.verified(db,account,first))
            with patch('rockingest_engine.accounts.task') as queued:
                health.credentials_changed(db,account,config)
                self.assertTrue(queued.call_args.args[3]['needsVision'])
                self.assertEqual(queued.call_args.args[3]['model'],'fixture')
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
            current=health.snapshot(db,account)
            self.assertNotEqual(current['generation'],first['generation'])
            self.assertFalse(health.failed(db,old,'agent_auth_revoked'))
            self.assertFalse(health.verified(db,old,first))
            self.assertFalse(health.admits(db,account))
            self.assertTrue(health.verified(db,account,current))
            self.assertTrue(health.admits(db,account))
            db.rollback()

    def test_recovery_requires_reading_the_image_instead_of_echoing_a_known_answer(self):
        from rockingest_engine import accounts,blobs
        account,_=self.configuration()
        with connect() as db:
            health.failed(db,account,'agent_auth_revoked')
            first=accounts.task(db,account['id'],'test',{'model':'fixture','needsVision':True})
        with patch.object(provider,'invoke',return_value={'output':{'ok':True}}):accounts.run_account(first)
        with connect() as db:
            self.assertFalse(health.admits(db,account))
            self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s',(first,)).fetchone()['state'],'failed')
            second=accounts.task(db,account['id'],'test',{'model':'fixture','needsVision':True})
        def checked(task,prompt,schema,identifier,attempt,settings,image,**kwargs):
            code=str(100000+int(hashlib.sha256(str(identifier).encode()).hexdigest(),16)%900000)
            self.assertNotIn(code,prompt)
            self.assertTrue(blobs.read(image).startswith(b'\x89PNG'))
            self.assertIsNotNone(kwargs['health_probe'])
            return {'output':{'code':code}}
        with patch.object(provider,'invoke',side_effect=checked):accounts.run_account(second)
        with connect() as db:
            self.assertTrue(health.admits(db,account))
            self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s',(second,)).fetchone()['state'],'succeeded')

    def test_a_check_on_a_busy_account_waits_its_turn_instead_of_failing(self):
        from rockingest_engine import accounts
        from rockingest_engine.provider_admission import Waiting,WAIT
        account,_=self.configuration()
        with connect() as db:
            job=accounts.task(db,account['id'],'test',{'model':'fixture','needsVision':False})
        with patch.object(provider,'invoke',side_effect=Waiting(WAIT,7)):
            self.assertEqual(accounts.run_account(job),7)
        with connect() as db:
            row=db.execute('SELECT state,error_code FROM account_tasks WHERE id=%s',(job,)).fetchone()
            self.assertEqual((row['state'],row['error_code']),('queued',WAIT))
        with patch.object(provider,'invoke',return_value={'output':{'ok':True}}):
            self.assertIsNone(accounts.run_account(job))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s',(job,)).fetchone()['state'],'succeeded')
            late=accounts.task(db,account['id'],'test',{'model':'fixture','needsVision':False})
            db.execute("UPDATE account_tasks SET created_at=now()-interval '31 minutes' WHERE id=%s",(late,))
        with patch.object(provider,'invoke',side_effect=Waiting(WAIT,7)):
            self.assertIsNone(accounts.run_account(late))
        with connect() as db:
            row=db.execute('SELECT state,error_code FROM account_tasks WHERE id=%s',(late,)).fetchone()
            self.assertEqual((row['state'],row['error_code']),('failed',WAIT),'A check cannot wait forever')

    def test_ordinary_success_cannot_clear_authentication_or_future_quota(self):
        account,_ = self.configuration()
        with connect() as db:
            health.failed(db,account,'agent_auth_revoked')
            db.execute("INSERT INTO cooldowns VALUES(%s,now()+interval '1 hour','subscription_rate_limited')",
                       ('provider:'+account['id'],))
            account_health.record_success(db,account['id'])
            self.assertFalse(health.admits(db,account))
            self.assertTrue(health.verified(db,account,health.snapshot(db,account)))
            self.assertIsNotNone(db.execute('SELECT 1 FROM cooldowns WHERE key=%s',('provider:'+account['id'],)).fetchone())
            db.rollback()

    def test_revoked_account_is_not_called_again_and_only_fresh_canary_recovers(self):
        account,config = self.configuration();settings={'revision':1,'configuration':config}
        failure=RuntimeError('private provider response');failure.error_code='agent_auth_revoked'
        with patch.object(provider,'native_api',side_effect=failure) as native:
            with self.assertRaises(RuntimeError):
                provider.invoke('topo_verification','fixture',{},uid(),0,settings)
            # No route remains: report it so the work settles instead of waiting.
            with self.assertRaisesRegex(RuntimeError,'provider_routes_unavailable'):
                provider.invoke('topo_verification','fixture',{},uid(),0,settings)
            self.assertEqual(native.call_count,1)
        with connect() as db: probe=health.snapshot(db,account)
        with patch.object(provider,'native_api',return_value=('{"ok":true}',{})) as native:
            result=provider.invoke('topo_verification','canary',{},uid(),0,settings,health_probe=probe)
            self.assertEqual(result['output'],{'ok':True})
            with connect() as db:
                self.assertFalse(health.admits(db,account))
                self.assertTrue(health.verified(db,account,probe))
            self.assertEqual(native.call_count,1)

    def test_authentication_failures_are_excluded_from_root_budget_but_retained(self):
        from rockingest_engine.interpretation_budget import used
        root,job=uid(),uid()
        with connect() as db:
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE units(id uuid,input jsonb) ON COMMIT DROP')
            db.execute('CREATE TEMP TABLE agent_attempts(unit_id uuid,error_code text,created_at timestamptz,reused_from_id uuid) ON COMMIT DROP')
            db.execute('INSERT INTO units VALUES(%s,%s)',(job,Jsonb({'interpretationId':root})))
            for code in [*health.AUTH_ERRORS,'subscription_rate_limited','agent_incomplete_output',None]:
                db.execute('INSERT INTO agent_attempts VALUES(%s,%s,now(),NULL)',(job,code))
            self.assertEqual(used(db,{'id':root}),2)
            self.assertEqual(db.execute('SELECT count(*) n FROM agent_attempts').fetchone()['n'],len(health.AUTH_ERRORS)+3)
            db.rollback()

    def keepalive_account(self):
        account,config = self.configuration()
        account.update(access_type='subscription');config['routing']['tasks']['topo_verification']['primary']['accessType']='subscription'
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(config),))
            db.execute('DELETE FROM connection_health WHERE connection_id=%s',(account['id'],))
        return account

    def test_idle_subscription_account_gets_a_keepalive_check(self):
        account=self.keepalive_account()
        with connect() as db, patch('rockingest_engine.accounts.enqueue'):
            self.assertIn(account['id'],health.keepalive(db))
            task=db.execute("SELECT * FROM account_tasks WHERE connection_id=%s AND kind='test'",(account['id'],)).fetchone()
            self.assertEqual((task['input']['model'],task['input']['needsVision']),('fixture',True))
            # The queued check counts as recent activity: no second check.
            self.assertNotIn(account['id'],health.keepalive(db))
            db.rollback()

    def test_signed_out_account_gets_no_keepalive_check(self):
        account=self.keepalive_account()
        with connect() as db, patch('rockingest_engine.accounts.enqueue'):
            health.failed(db,account,'agent_auth_revoked')
            self.assertNotIn(account['id'],health.keepalive(db))
            db.rollback()

