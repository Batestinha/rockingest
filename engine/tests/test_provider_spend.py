"""Real transactions: overlapping paid calls must share one hard allowance."""
import unittest
from concurrent.futures import ThreadPoolExecutor

from rockingest_engine import provider_spend as spend, provider_prices as prices
from rockingest_engine.db import connect, uid


class PriceTests(unittest.TestCase):
    def test_cache_and_reasoning_are_not_double_charged(self):
        rate=prices.price('openai','gpt-6.1-terra')
        self.assertEqual(prices.cost(rate,{'input_tokens':100,'output_tokens':10,
            'input_tokens_details':{'cached_tokens':20},'output_tokens_details':{'reasoning_tokens':5}}),131)

    def test_long_context_and_unknown_billing_are_conservative(self):
        rate=prices.price('anthropic','claude-haiku-5-5')
        self.assertEqual(prices.cost(rate,{'input_tokens':100001,'output_tokens':10}),50026)
        with self.assertRaises(prices.Unpriced):prices.cost(rate,{'input_tokens':1,'output_tokens':1,'speed':'fast'})
        with self.assertRaises(prices.Unpriced):prices.cost(rate,{'input_tokens':1})
        with self.assertRaises(prices.Unpriced):prices.price('openai','unannounced')


class SpendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        self.account={'id':uid(),'provider':'openai','access_type':'api','capabilities':{}}
        with connect() as db:
            row=spend.bootstrap(db,self.account)
            self.key=row['account_key']
            db.execute('UPDATE provider_spend_accounts SET monthly_limit_microusd=5000 WHERE account_key=%s',(self.key,))

    def reserve(self,identifier=None):
        identifier=identifier or uid()
        with connect() as db:spend.reserve(db,self.account,identifier,'gpt-6.1-terra',1000,100)
        return identifier

    def test_parallel_reservations_cannot_overspend(self):
        def run(_):
            try:self.reserve();return True
            except spend.SpendWait:return False
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,range(2)))
        self.assertEqual(sorted(results),[False,True])
        with connect() as db:self.assertEqual(spend.totals(db,self.key)['reserved'],3000)

    def test_timeout_retains_allowance_and_late_usage_settles_once(self):
        identifier=self.reserve()
        with connect() as db:
            spend.settle(db,identifier,error='agent_provider_unavailable')
            self.assertEqual(spend.totals(db,self.key)['reserved'],3000)
            spend.settle(db,identifier,{'input_tokens':10,'output_tokens':1})
            spend.settle(db,identifier,{'input_tokens':999,'output_tokens':999})
            self.assertEqual(spend.totals(db,self.key)['spent'],15)
            self.assertEqual(spend.totals(db,self.key)['reserved'],0)

    def test_replay_and_month_boundary_do_not_release_unknown_calls(self):
        identifier=self.reserve()
        with self.assertRaises(spend.SpendWait):self.reserve(identifier)
        with connect() as db:
            db.execute("UPDATE provider_spend_entries SET period=period-interval '1 month' WHERE attempt_id=%s",(identifier,))
            self.assertEqual(spend.totals(db,self.key)['reserved'],3000)
        with self.assertRaises(spend.SpendWait):self.reserve()

    def test_explicit_nonbillable_rejection_releases_reservation(self):
        identifier=self.reserve()
        with connect() as db:
            spend.settle(db,identifier,error='agent_request_rejected')
            self.assertEqual(spend.totals(db,self.key)['reserved'],0)
        self.reserve()

    def test_identity_aliases_share_limit_and_history(self):
        same={'provider':'openai','access_type':'api','capabilities':{'accountCredentialMetadata':{'providerAccountKey':'fixture-'+uid()}}}
        with connect() as db:
            a=spend.ensure(db,{**same,'id':uid()});b=spend.ensure(db,{**same,'id':uid()})
            self.assertEqual(a['account_key'],b['account_key'])

    def test_alias_history_is_reconciled_even_after_first_connection_bootstraps(self):
        from psycopg.types.json import Jsonb
        identity={'provider':'openai','access_type':'api','capabilities':{'accountCredentialMetadata':{'providerAccountKey':'fixture-'+uid()}}}
        a,b={**identity,'id':uid()},{**identity,'id':uid()}
        with connect() as db:
            first=spend.bootstrap(db,a)
            attempt=uid()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,selection,usage)
                VALUES(%s,%s,0,'topo_extraction',%s,'openai','gpt-6.1-terra',1,'{}',%s,'failed',%s,%s)''',
                (attempt,uid(),b['id'],'a'*64,Jsonb({'choice':{'model':'gpt-6.1-terra'}}),Jsonb({'input_tokens':100,'output_tokens':10})))
            second=spend.bootstrap(db,b)
            self.assertEqual(first['account_key'],second['account_key'])
            self.assertEqual(spend.totals(db,first['account_key'])['spent'],150)
            spend.bootstrap(db,b)
            self.assertEqual(spend.totals(db,first['account_key'])['spent'],150)

    def test_rotated_and_readded_credentials_keep_the_same_allowance(self):
        with connect() as db:
            first=spend.ensure(db,self.account)
            rotated={**self.account,'name':'Renamed','capabilities':{'credentialFingerprintSuffix':'fixture-'+uid()}}
            self.assertEqual(spend.ensure(db,rotated)['account_key'],first['account_key'])
            readded={**rotated,'id':uid()}
            self.assertEqual(spend.ensure(db,readded)['account_key'],first['account_key'])
            self.assertEqual(spend.ensure(db,readded)['monthly_limit_microusd'],5000)
