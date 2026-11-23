import unittest
from unittest.mock import patch

from rockingest_engine import provider_admission as admission


def account(identifier, provider, access='subscription'):
    return {'id': identifier, 'provider': provider, 'access_type': access, 'credential_file': f'/creds/{identifier}/c.json'}


class WaitForTheBestUsableProvider(unittest.TestCase):
    """Two or more usable providers follow the listed order. One usable provider is used at once."""

    def plan(self, routes, occupied=()):
        request = {'work_id': 'w1'}
        with patch.object(admission, 'options', return_value=routes):
            return admission.plan([request], {}, [], occupied=[admission.exclusive_key(a) for a in occupied])

    def test_a_busy_best_provider_is_waited_for_not_handed_to_a_worse_one(self):
        claude, grok = account('c1', 'anthropic'), account('g1', 'xai')
        self.assertEqual(self.plan([(claude, {}), (grok, {})], occupied=[claude]), {})

    def test_grok_runs_when_it_is_the_only_usable_provider(self):
        grok = account('g1', 'xai')  # The others are down: not signed in, rejected, or disabled.
        self.assertEqual(self.plan([(grok, {})])['w1'][0]['id'], 'g1')

    def test_another_account_of_the_best_provider_may_take_the_turn(self):
        first, second, grok = account('c1', 'anthropic'), account('c2', 'anthropic'), account('g1', 'xai')
        self.assertEqual(self.plan([(first, {}), (second, {}), (grok, {})], occupied=[first])['w1'][0]['id'], 'c2')

    def test_a_busy_best_provider_is_not_replaced_by_a_free_worse_one(self):
        claude, api = account('c1', 'anthropic'), account('a1', 'openai', 'api')
        self.assertEqual(self.plan([(claude, {}), (api, {})], occupied=[claude]), {})

    def test_a_busy_worse_provider_does_not_block_the_free_best(self):
        openai, claude = account('o1', 'openai'), account('c1', 'anthropic')
        self.assertEqual(self.plan([(openai, {}), (claude, {})], occupied=[claude])['w1'][0]['id'], 'o1')

    def test_a_down_provider_is_not_waited_for(self):
        # The preferred provider is absent because it cannot take the job.
        grok = account('g1', 'xai')
        self.assertEqual(self.plan([(grok, {})], occupied=[account('c1', 'anthropic')])['w1'][0]['id'], 'g1')


if __name__ == '__main__':
    unittest.main()
