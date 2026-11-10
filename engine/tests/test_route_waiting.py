import unittest
from unittest.mock import patch

from rockingest_engine import provider_admission as admission


def account(identifier, provider, access='subscription'):
    return {'id': identifier, 'provider': provider, 'access_type': access, 'credential_file': f'/creds/{identifier}/c.json'}


class WaitForThePreferredRoute(unittest.TestCase):
    """User rules 2026-10-24/11-03: Grok is a last-resort fallback; a busy subscription is waited for (2026-11-10)."""

    def plan(self, routes, occupied=()):
        request = {'work_id': 'w1'}
        with patch.object(admission, 'options', return_value=routes):
            return admission.plan([request], {}, [], occupied=[admission.exclusive_key(a) for a in occupied])

    def test_a_busy_claude_subscription_is_waited_for_not_handed_to_grok(self):
        claude, grok = account('c1', 'anthropic'), account('g1', 'xai')
        self.assertEqual(self.plan([(claude, {}), (grok, {})], occupied=[claude]), {})

    def test_grok_runs_when_no_claude_account_is_usable(self):
        grok = account('g1', 'xai')  # Claude filtered out of the options: cooldown, disabled or failing health
        self.assertEqual(self.plan([(grok, {})])['w1'][0]['id'], 'g1')

    def test_another_claude_account_may_take_the_turn(self):
        first, second, grok = account('c1', 'anthropic'), account('c2', 'anthropic'), account('g1', 'xai')
        self.assertEqual(self.plan([(first, {}), (second, {}), (grok, {})], occupied=[first])['w1'][0]['id'], 'c2')

    def test_a_busy_subscription_never_falls_through_to_the_paid_api(self):
        claude, api = account('c1', 'anthropic'), account('a1', 'openai', 'api')
        self.assertEqual(self.plan([(claude, {}), (api, {})], occupied=[claude]), {})


if __name__ == '__main__':
    unittest.main()
