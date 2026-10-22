import unittest
from run_metrics import cost
from bench_report import tokens


class CostAccountingTests(unittest.TestCase):
    def test_failed_paid_call_counts_once_and_replay_is_free(self):
        call={'reused':False,'error_code':'provider_output_invalid_json','usage_known':True,
              'input_total':100,'input_cached':20,'output_tokens':5,'seconds':60}
        self.assertEqual(cost(call),{'inputTokens':100,'cachedInputTokens':20,'outputTokens':5,
                                     'modelMinutes':1,'unknownUsageCalls':0})
        self.assertEqual(sum(cost({**call,'reused':True}).values()),0)

    def test_missing_usage_after_a_mid_session_limit_is_unproven(self):
        call={'reused':False,'error_code':'subscription_rate_limited','usage_known':False,
              'input_total':0,'input_cached':0,'output_tokens':0,'seconds':60}
        self.assertEqual(cost(call)['unknownUsageCalls'],1)
        self.assertEqual(cost({**call,'error_code':'agent_credential_busy'})['unknownUsageCalls'],0)

    def test_openai_cached_tokens_are_already_in_its_input_total(self):
        self.assertEqual(tokens({'input_tokens':100,'cached_input_tokens':40,'output_tokens':5},'openai'),(100,40,5))
        self.assertEqual(tokens({'input_tokens':60,'cache_read_input_tokens':40,'output_tokens':5},'xai'),(100,40,5))
