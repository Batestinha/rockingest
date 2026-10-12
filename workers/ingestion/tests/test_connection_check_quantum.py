import os
import unittest
from unittest.mock import patch

from climbing_ingest_worker import agent_broker


def result(outcome, reason='connection_verified', retry=None):
    return {'outcome':outcome,'reason':reason,'retryAt':retry}


class ConnectionCheckQuantumTest(unittest.TestCase):
    def run_quantum(self, check, clock=lambda:1000, *, quantum=180):
        with patch.dict(os.environ,{'TOPOMARE_WORK_QUANTUM_SECONDS':str(quantum)}), \
                patch.object(agent_broker,'run_connection_check',side_effect=check), \
                patch.object(agent_broker.time,'monotonic',side_effect=clock):
            return agent_broker.run_connection_checks()

    def test_one_admission_drains_ten_ready_configurations(self):
        now=[1000]
        budgets=[]
        def check(*,timeout_seconds):
            budgets.append(timeout_seconds)
            now[0]+=2
            return result('completed') if len(budgets)<=10 else result('idle')
        outcome=self.run_quantum(check,lambda:now[0])
        self.assertEqual(outcome['outcome'],'completed')
        self.assertEqual(len(budgets),11)
        self.assertEqual(budgets,[170-2*n for n in range(11)])

    def test_slow_check_yields_before_claiming_another_without_enough_time(self):
        now=[1000]
        calls=[]
        def check(*,timeout_seconds):
            calls.append(timeout_seconds)
            now[0]+=125
            return result('completed')
        self.assertEqual(self.run_quantum(check,lambda:now[0])['outcome'],'progressed')
        self.assertEqual(calls,[170])

    def test_minimum_quantum_claims_work_despite_startup_time(self):
        now=[1000]
        calls=[]
        def clock():
            now[0]+=0.01
            return now[0]
        def check(*,timeout_seconds):
            calls.append(timeout_seconds)
            now[0]+=40
            return result('completed')
        self.assertEqual(self.run_quantum(check,clock,quantum=60)['outcome'],'progressed')
        self.assertEqual(calls,[49])

    def test_empty_or_unavailable_queue_exits_without_polling(self):
        calls=[]
        def check(**_):
            calls.append(True)
            return result('idle')
        self.assertEqual(self.run_quantum(check)['outcome'],'idle')
        self.assertEqual(len(calls),1)

    def test_item_bound_prevents_an_endless_fast_queue_owning_the_lane(self):
        calls=[]
        def check(**_):
            calls.append(True)
            return result('completed')
        self.assertEqual(self.run_quantum(check)['outcome'],'progressed')
        self.assertEqual(len(calls),32)

    def test_another_accounts_success_does_not_hide_failure_or_retry(self):
        for blocked in [result('failed','agent_auth_failed'),
                        result('deferred','agent_account_cooldown','2026-10-09T17:00:00Z')]:
            with self.subTest(blocked=blocked):
                sequence=iter([blocked,result('completed'),result('idle')])
                expected={**blocked,'outcome':'progressed'} if blocked['outcome']=='deferred' else blocked
                self.assertEqual(self.run_quantum(lambda **_:next(sequence)),expected)

    def test_multiple_cooldowns_keep_the_earliest_retry_visible(self):
        earlier='2026-10-09T17:00:00Z'
        sequence=iter([result('deferred','agent_account_cooldown','2026-10-09T18:00:00Z'),
            result('deferred','agent_account_cooldown',earlier),result('idle')])
        self.assertEqual(self.run_quantum(lambda **_:next(sequence))['retryAt'],earlier)

    def test_invalid_quantum_cannot_claim_work(self):
        for value in ['0','59','181','invalid']:
            with self.subTest(value=value),patch.dict(os.environ,{'TOPOMARE_WORK_QUANTUM_SECONDS':value}), \
                    patch.object(agent_broker,'run_connection_check') as check:
                with self.assertRaises(ValueError):agent_broker.run_connection_checks()
                check.assert_not_called()


if __name__=='__main__':unittest.main()
